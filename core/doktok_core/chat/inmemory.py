"""In-memory chat-thread repository for tests and local/dev runs (tenant-scoped, M6.4 #248)."""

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


class InMemoryChatThreadRepository:
    def __init__(self) -> None:
        self._threads: dict[tuple[str, str], ChatThread] = {}
        self._messages: dict[tuple[str, str], list[ChatMessage]] = {}
        self._summaries: dict[tuple[str, str], tuple[str, int]] = {}

    def get_summary(self, tenant_id: str, thread_id: str) -> tuple[str, int]:
        return self._summaries.get((tenant_id, thread_id), ("", 0))

    def update_summary(
        self, tenant_id: str, thread_id: str, summary: str, summary_through: int
    ) -> None:
        self._summaries[(tenant_id, thread_id)] = (summary, summary_through)

    def create_thread(self, tenant_id: str, title: str = "") -> ChatThread:
        now = datetime.now(UTC)
        thread = ChatThread(id=uuid.uuid4().hex, title=title, created_at=now, updated_at=now)
        self._threads[(tenant_id, thread.id)] = thread
        self._messages[(tenant_id, thread.id)] = []
        return thread

    def list_threads(self, tenant_id: str, *, limit: int = 50) -> list[ChatThread]:
        threads = []
        for (tid, _), t in self._threads.items():
            if tid != tenant_id:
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

    def get_messages(self, tenant_id: str, thread_id: str) -> list[ChatMessage]:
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
    ) -> ChatMessage:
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
    ) -> ChatMessage | None:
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
            }
        )
        msgs[idx] = updated
        thread = self._threads.get((tenant_id, thread_id))
        if thread is not None:
            self._threads[(tenant_id, thread_id)] = thread.model_copy(
                update={"updated_at": datetime.now(UTC)}
            )
        return updated

    def thread_exists(self, tenant_id: str, thread_id: str) -> bool:
        return (tenant_id, thread_id) in self._threads

    def delete_thread(self, tenant_id: str, thread_id: str) -> None:
        self._threads.pop((tenant_id, thread_id), None)
        self._messages.pop((tenant_id, thread_id), None)

    def delete_messages_from(self, tenant_id: str, thread_id: str, message_id: str) -> int:
        msgs = self._messages.get((tenant_id, thread_id))
        if not msgs:
            return 0
        idx = next((i for i, m in enumerate(msgs) if m.id == message_id), None)
        if idx is None:
            return 0
        removed = len(msgs) - idx
        self._messages[(tenant_id, thread_id)] = msgs[:idx]
        return removed

    def update_title(self, tenant_id: str, thread_id: str, title: str) -> ChatThread | None:
        thread = self._threads.get((tenant_id, thread_id))
        if thread is None:
            return None
        updated = thread.model_copy(update={"title": title, "title_source": "manual"})
        self._threads[(tenant_id, thread_id)] = updated
        return updated.model_copy(
            update={"message_count": len(self._messages.get((tenant_id, thread_id), []))}
        )

    def set_auto_title(self, tenant_id: str, thread_id: str, title: str) -> None:
        clean = title.strip()
        thread = self._threads.get((tenant_id, thread_id))
        if thread is None or not clean or thread.title_source != "auto":
            return
        self._threads[(tenant_id, thread_id)] = thread.model_copy(update={"title": clean})
