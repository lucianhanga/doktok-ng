"""In-memory chat-thread repository for tests and local/dev runs (user-scoped, M6.4 #248, #1139)."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

from doktok_contracts.schemas import (
    ChatAnswerVersion,
    ChatMessage,
    ChatThread,
    Citation,
    Memory,
    MemorySource,
    MessageLearningState,
    RankedChunk,
    TraceStep,
    TurnMetrics,
)


class InMemoryMemoryRepository:
    """In-memory ``MemoryRepository`` for tests/dev: cosine recall over stored embeddings."""

    def __init__(self) -> None:
        self._rows: list[tuple[str, Memory, list[float]]] = []

    def remember(self, tenant_id: str, memory: Memory, embedding: list[float]) -> None:
        if any(m.id == memory.id for _, m, _ in self._rows):
            return
        self._rows.append((tenant_id, memory, embedding))

    def recall(
        self,
        tenant_id: str,
        embedding: list[float],
        *,
        limit: int = 5,
        min_similarity: float = 0.0,
    ) -> list[Memory]:
        def cosine(a: list[float], b: list[float]) -> float:
            dot = sum(x * y for x, y in zip(a, b, strict=False))
            na = sum(x * x for x in a) ** 0.5
            nb = sum(y * y for y in b) ** 0.5
            return dot / (na * nb) if na and nb else 0.0

        scored = [
            (cosine(embedding, vec), m)
            for tid, m, vec in self._rows
            if tid == tenant_id and not m.superseded and cosine(embedding, vec) >= min_similarity
        ]
        scored.sort(key=lambda s: s[0], reverse=True)
        return [m for _, m in scored[:limit]]

    def supersede(self, tenant_id: str, memory_ids: Sequence[str]) -> int:
        wanted = set(memory_ids)
        count = 0
        for i, (tid, m, vec) in enumerate(self._rows):
            if tid == tenant_id and m.id in wanted and not m.superseded:
                self._rows[i] = (tid, m.model_copy(update={"superseded": True}), vec)
                count += 1
        return count

    def list_memories(self, tenant_id: str, *, limit: int = 200) -> list[Memory]:
        rows = [m for tid, m, _ in self._rows if tid == tenant_id and not m.superseded]
        return list(reversed(rows))[:limit]

    def delete_memory(self, tenant_id: str, memory_id: str) -> None:
        self._rows = [
            row for row in self._rows if not (row[0] == tenant_id and row[1].id == memory_id)
        ]

    def forget_all(self, tenant_id: str) -> int:
        before = len(self._rows)
        self._rows = [row for row in self._rows if row[0] != tenant_id]
        return before - len(self._rows)


def _thread_visible(thread: ChatThread | None, user_id: str | None, is_admin: bool) -> bool:
    if thread is None:
        return False
    if user_id is None:
        return True
    if thread.user_id == user_id:
        return True
    return thread.user_id is None and is_admin


class InMemoryChatThreadRepository:
    def __init__(self) -> None:
        self._threads: dict[tuple[str, str], ChatThread] = {}
        self._messages: dict[tuple[str, str], list[ChatMessage]] = {}
        self._summaries: dict[tuple[str, str], tuple[str, int]] = {}

    def _accessible(
        self, tenant_id: str, thread_id: str, user_id: str | None, is_admin: bool
    ) -> bool:
        return _thread_visible(self._threads.get((tenant_id, thread_id)), user_id, is_admin)

    def _summary_allowed(
        self, tenant_id: str, thread_id: str, user_id: str | None, is_admin: bool
    ) -> bool:
        thread = self._threads.get((tenant_id, thread_id))
        return thread is None or _thread_visible(thread, user_id, is_admin)

    def get_summary(
        self,
        tenant_id: str,
        thread_id: str,
        *,
        user_id: str | None = None,
        is_admin: bool = False,
    ) -> tuple[str, int]:
        if not self._summary_allowed(tenant_id, thread_id, user_id, is_admin):
            return "", 0
        return self._summaries.get((tenant_id, thread_id), ("", 0))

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
        if self._summary_allowed(tenant_id, thread_id, user_id, is_admin):
            self._summaries[(tenant_id, thread_id)] = (summary, summary_through)

    def create_thread(
        self, tenant_id: str, title: str = "", *, user_id: str | None = None
    ) -> ChatThread:
        now = datetime.now(UTC)
        thread = ChatThread(
            id=uuid.uuid4().hex,
            title=title,
            created_at=now,
            updated_at=now,
            user_id=user_id or None,
        )
        self._threads[(tenant_id, thread.id)] = thread
        self._messages[(tenant_id, thread.id)] = []
        return thread

    def list_threads(
        self,
        tenant_id: str,
        *,
        limit: int = 50,
        user_id: str | None = None,
        is_admin: bool = False,
    ) -> list[ChatThread]:
        threads = []
        for (tid, _), t in self._threads.items():
            if tid != tenant_id or not _thread_visible(t, user_id, is_admin):
                continue
            msgs = self._messages.get((tid, t.id), [])
            tokens = sum(m.metrics.total_tokens for m in msgs if m.metrics is not None)
            ms = sum(m.metrics.total_ms for m in msgs if m.metrics is not None)
            first_q = next((m.content for m in msgs if m.role == "user"), "")
            threads.append(
                t.model_copy(
                    update={
                        "message_count": len(msgs),
                        "total_tokens": tokens,
                        "total_inference_ms": ms,
                        "preview": first_q[:500] if first_q else None,
                    }
                )
            )
        threads.sort(key=lambda t: t.updated_at, reverse=True)
        return threads[:limit]

    def get_messages(
        self,
        tenant_id: str,
        thread_id: str,
        *,
        user_id: str | None = None,
        is_admin: bool = False,
    ) -> list[ChatMessage]:
        if not self._accessible(tenant_id, thread_id, user_id, is_admin):
            return []
        return list(self._messages.get((tenant_id, thread_id), []))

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
        grounded: bool | None = None,
        learning_status: str | None = None,
        answer_origin: str | None = None,
        user_id: str | None = None,
        is_admin: bool = False,
    ) -> ChatMessage:
        if (tenant_id, thread_id) in self._threads and not self._accessible(
            tenant_id, thread_id, user_id, is_admin
        ):
            raise KeyError("thread not found")
        message = ChatMessage(
            id=uuid.uuid4().hex,
            role=role,
            content=content,
            created_at=datetime.now(UTC),
            reasoning=reasoning,
            citations=list(citations or []),
            ranking=list(ranking or []),
            metrics=metrics,
            steps=list(steps or []),
            memories=list(memories or []),
            agent_mode=agent_mode,
            grounded=grounded,
            learning_status=learning_status,
            answer_origin=answer_origin,
        )
        self._messages.setdefault((tenant_id, thread_id), []).append(message)
        thread = self._threads.get((tenant_id, thread_id))
        if thread is not None:
            # Auto-seed the title from the first message only while still auto (never overwrite a
            # manual rename).
            title = thread.title
            if thread.title_source == "auto" and not title:
                title = content[:80]
            self._threads[(tenant_id, thread_id)] = thread.model_copy(
                update={"updated_at": message.created_at, "title": title}
            )
        return message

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
        grounded: bool | None = None,
        learning_status: str | None = None,
        answer_origin: str | None = None,
        user_id: str | None = None,
        is_admin: bool = False,
    ) -> ChatMessage | None:
        if not self._accessible(tenant_id, thread_id, user_id, is_admin):
            return None
        msgs = self._messages.get((tenant_id, thread_id))
        if msgs is None:
            return None
        idx = next(
            (i for i, m in enumerate(msgs) if m.id == message_id and m.role == "assistant"),
            None,
        )
        if idx is None:
            return None
        current = msgs[idx]
        snapshot = ChatAnswerVersion(
            content=current.content,
            reasoning=current.reasoning,
            citations=current.citations,
            ranking=current.ranking,
            metrics=current.metrics,
            steps=current.steps,
            memories=current.memories,
            agent_mode=current.agent_mode,
            grounded=current.grounded,
            created_at=current.created_at,
        )
        previous = [*current.previous_answers, snapshot][-9:]
        updated = current.model_copy(
            update={
                "content": content,
                "reasoning": reasoning,
                "citations": list(citations or []),
                "ranking": list(ranking or []),
                "metrics": metrics,
                "steps": list(steps or []),
                "memories": list(memories or []),
                "agent_mode": agent_mode,
                "previous_answers": previous,
                "grounded": grounded,
                "learning_status": learning_status,
                "answer_origin": answer_origin,
            }
        )
        msgs[idx] = updated
        thread = self._threads.get((tenant_id, thread_id))
        if thread is not None:
            self._threads[(tenant_id, thread_id)] = thread.model_copy(
                update={"updated_at": datetime.now(UTC)}
            )
        return updated

    def _find_visible_message(
        self, tenant_id: str, message_id: str, user_id: str | None, is_admin: bool
    ) -> tuple[str, int] | None:
        for (tid, thid), msgs in self._messages.items():
            if tid != tenant_id or not self._accessible(tid, thid, user_id, is_admin):
                continue
            for idx, m in enumerate(msgs):
                if m.id == message_id:
                    return thid, idx
        return None

    def set_message_learning_status(
        self,
        tenant_id: str,
        message_id: str,
        status: str,
        *,
        user_id: str | None = None,
        is_admin: bool = False,
    ) -> bool:
        found = self._find_visible_message(tenant_id, message_id, user_id, is_admin)
        if found is None:
            return False
        thid, idx = found
        msgs = self._messages[(tenant_id, thid)]
        msgs[idx] = msgs[idx].model_copy(update={"learning_status": status})
        return True

    def get_message_learning_state(
        self,
        tenant_id: str,
        message_id: str,
        *,
        user_id: str | None = None,
        is_admin: bool = False,
    ) -> MessageLearningState | None:
        found = self._find_visible_message(tenant_id, message_id, user_id, is_admin)
        if found is None:
            return None
        thid, idx = found
        m = self._messages[(tenant_id, thid)][idx]
        return MessageLearningState(
            learning_status=m.learning_status,
            answer_origin=m.answer_origin,
            grounded=m.grounded,
            thread_id=thid,
        )

    def thread_exists(
        self,
        tenant_id: str,
        thread_id: str,
        *,
        user_id: str | None = None,
        is_admin: bool = False,
    ) -> bool:
        return self._accessible(tenant_id, thread_id, user_id, is_admin)

    def delete_thread(
        self,
        tenant_id: str,
        thread_id: str,
        *,
        user_id: str | None = None,
        is_admin: bool = False,
    ) -> None:
        if not self._accessible(tenant_id, thread_id, user_id, is_admin):
            return
        self._threads.pop((tenant_id, thread_id), None)
        self._messages.pop((tenant_id, thread_id), None)
        self._summaries.pop((tenant_id, thread_id), None)

    def delete_messages_from(
        self,
        tenant_id: str,
        thread_id: str,
        message_id: str,
        *,
        user_id: str | None = None,
        is_admin: bool = False,
    ) -> int:
        if not self._accessible(tenant_id, thread_id, user_id, is_admin):
            return 0
        msgs = self._messages.get((tenant_id, thread_id))
        if not msgs:
            return 0
        idx = next((i for i, m in enumerate(msgs) if m.id == message_id), None)
        if idx is None:
            return 0
        removed = len(msgs) - idx
        self._messages[(tenant_id, thread_id)] = msgs[:idx]
        self._summaries[(tenant_id, thread_id)] = ("", 0)
        return removed

    def update_title(
        self,
        tenant_id: str,
        thread_id: str,
        title: str,
        *,
        user_id: str | None = None,
        is_admin: bool = False,
    ) -> ChatThread | None:
        if not self._accessible(tenant_id, thread_id, user_id, is_admin):
            return None
        thread = self._threads[(tenant_id, thread_id)]
        updated = thread.model_copy(update={"title": title, "title_source": "manual"})
        self._threads[(tenant_id, thread_id)] = updated
        return updated.model_copy(
            update={"message_count": len(self._messages.get((tenant_id, thread_id), []))}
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
        thread = self._threads.get((tenant_id, thread_id))
        if (
            not self._accessible(tenant_id, thread_id, user_id, is_admin)
            or thread is None
            or not clean
            or thread.title_source != "auto"
        ):
            return
        self._threads[(tenant_id, thread_id)] = thread.model_copy(update={"title": clean})
