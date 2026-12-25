"""Long-term semantic memory for chat (ADR-0022): recall relevant facts from past conversations
and write a memory after a turn. Opt-in per turn (default off = private / "incognito"); both
recall and write are best-effort and never break the turn. Cross-thread, tenant-scoped.
"""

from __future__ import annotations

import logging
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from doktok_contracts.ports import (
    ChatModelProvider,
    EmbeddingProvider,
    MemoryRepository,
)
from doktok_contracts.schemas import ChatTurn, Memory

from doktok_core.chat.pipeline_common import REFUSAL, parse_first_json

logger = logging.getLogger("doktok.chat.memory")

RECALL_LIMIT = 4
_MEMORY_CHARS = 2000


def recall_context(
    repo: MemoryRepository,
    embeddings: EmbeddingProvider,
    tenant_id: str,
    question: str,
    *,
    limit: int = RECALL_LIMIT,
) -> list[ChatTurn]:
    """The relevant long-term memories for ``question`` as a single system context turn (empty list
    when memory is unavailable or nothing is recalled - so callers can always splice it in)."""
    try:
        vector = embeddings.embed([question])[0]
        memories = repo.recall(tenant_id, vector, limit=limit)
    except Exception:  # noqa: BLE001 - recall is best-effort; never break the turn
        logger.debug("memory recall failed", exc_info=True)
        return []
    if not memories:
        return []
    body = "\n".join(f"- {m.text}" for m in memories)
    content = f"Relevant memories from earlier conversations:\n{body}"
    return [ChatTurn(role="system", content=content[:8000])]


def remember_turn(
    repo: MemoryRepository,
    embeddings: EmbeddingProvider,
    tenant_id: str,
    question: str,
    answer: str,
    *,
    thread_id: str | None = None,
) -> None:
    """Store a memory summarizing a completed turn (best-effort; a failure is swallowed)."""
    text = f"Q: {question}\nA: {answer}".strip()[:_MEMORY_CHARS]
    if not text:
        return
    source = {"thread_id": thread_id} if thread_id else {}
    try:
        vector = embeddings.embed([text])[0]
        repo.remember(
            tenant_id,
            Memory(id=uuid.uuid4().hex, kind="conversation", text=text, source=source),
            vector,
        )
    except Exception:  # noqa: BLE001 - writing memory must not fail the turn
        logger.debug("memory write failed", exc_info=True)


_EXECUTOR: ThreadPoolExecutor | None = None
_EXECUTOR_LOCK = threading.Lock()
_QUEUE_SEM = threading.BoundedSemaphore(6)


def _get_executor() -> ThreadPoolExecutor:
    global _EXECUTOR
    if _EXECUTOR is None:
        with _EXECUTOR_LOCK:
            if _EXECUTOR is None:
                _EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="chat-memory")
    return _EXECUTOR


def _norm(text: str) -> str:
    return " ".join(text.split()).casefold()


def recall_user_memories(
    repo: MemoryRepository,
    embeddings: EmbeddingProvider,
    tenant_id: str,
    query: str,
    *,
    limit: int = 5,
    min_similarity: float = 0.35,
) -> list[str]:
    """Recall durable user facts above ``min_similarity``, deduplicated by normalized text."""
    try:
        vector = embeddings.embed([query])[0]
        memories = repo.recall(tenant_id, vector, limit=limit, min_similarity=min_similarity)
    except Exception:  # noqa: BLE001 - recall is best-effort
        logger.debug("user memory recall failed", exc_info=True)
        return []
    seen: set[str] = set()
    out: list[str] = []
    for m in memories:
        key = _norm(m.text)
        if key and key not in seen:
            seen.add(key)
            out.append(m.text)
    return out[:limit]


def _build_consolidation_prompt(
    question: str,
    answer: str,
    candidates: list[Memory],
) -> str:
    cand_lines = (
        "\n".join(f"- id={m.id}: {m.text}" for m in candidates) if candidates else "- (none)"
    )
    return (
        "Extract durable facts about the USER (preferences, instructions, profile facts, "
        "corrections to earlier user facts) from this conversation turn.\n"
        "Rules:\n"
        "- Store ONLY lasting user facts/preferences/corrections, never facts from documents "
        "or one-off answers.\n"
        "- Do not restate generic small talk or transient requests.\n"
        "- If a new fact contradicts an existing candidate memory, include that candidate's id "
        "in supersede_ids. Use ONLY candidate ids listed below.\n"
        "- Do not repeat facts already present verbatim in existing memories.\n"
        "- Output AT MOST 3 facts, each AT MOST 180 characters. Strings only.\n"
        'Respond with JSON only: {"add": ["fact", ...], "supersede_ids": ["id", ...]}.\n\n'
        f"Existing memories (candidates):\n{cand_lines}\n\n"
        f"User: {question}\nAssistant: {answer}\n"
    )


def consolidate_memory_now(
    repo: MemoryRepository,
    embeddings: EmbeddingProvider,
    llm: ChatModelProvider,
    tenant_id: str,
    question: str,
    answer: str,
    *,
    thread_id: str | None = None,
    min_similarity: float = 0.35,
) -> int:
    """Distill durable user facts and supersede contradicted candidates (best-effort)."""
    if len(question.strip()) < 20 or len(answer.strip()) < 20 or answer.strip() == REFUSAL:
        return 0
    # Candidate recall stays unfiltered so contradictions with low-cosine wording surface.
    try:
        q_vec = embeddings.embed([question + "\n" + answer[:600]])[0]
        candidates = repo.recall(tenant_id, q_vec, limit=8, min_similarity=0.0)
        raw = llm.complete(_build_consolidation_prompt(question, answer, candidates))
        parsed: Any = parse_first_json(raw)
        if not isinstance(parsed, dict):
            return 0
        add_raw = parsed.get("add")
        supersede_raw = parsed.get("supersede_ids")
        adds = (
            [" ".join(x.split())[:180] for x in add_raw if isinstance(x, str) and x.strip()]
            if isinstance(add_raw, list)
            else []
        )
        supersede_ids = [str(x) for x in supersede_raw] if isinstance(supersede_raw, list) else []
        if not adds:
            return 0
        existing_active = {
            _norm(m.text)
            for m in repo.list_memories(tenant_id)
            if not getattr(m, "superseded", False)
        }
        seen_new: set[str] = set()
        to_add: list[str] = []
        for fact in adds:
            key = _norm(fact)
            if key and key not in existing_active and key not in seen_new:
                seen_new.add(key)
                to_add.append(fact)
        if not to_add:
            return 0
        to_add = to_add[:3]
        vectors = embeddings.embed(to_add)
        source = {"thread_id": thread_id} if thread_id else {}
        added = 0
        for fact, vec in zip(to_add, vectors, strict=True):
            repo.remember(
                tenant_id,
                Memory(id=uuid.uuid4().hex, kind="user_fact", text=fact[:180], source=source),
                vec,
            )
            added += 1
        candidate_ids = {m.id for m in candidates}
        valid_supersede = [cid for cid in dict.fromkeys(supersede_ids) if cid in candidate_ids]
        if added and valid_supersede:
            repo.supersede(tenant_id, valid_supersede)
        return added
    except Exception:  # noqa: BLE001 - consolidation must never break or block a turn
        logger.debug("memory consolidation failed", exc_info=True)
        return 0


def schedule_memory_consolidation(
    repo: MemoryRepository,
    embeddings: EmbeddingProvider,
    llm: ChatModelProvider,
    tenant_id: str,
    question: str,
    answer: str,
    *,
    thread_id: str | None = None,
    min_similarity: float = 0.35,
) -> None:
    """Run memory consolidation asynchronously on a single background worker."""
    if len(question.strip()) < 20 or len(answer.strip()) < 20 or answer.strip() == REFUSAL:
        return

    if not _QUEUE_SEM.acquire(blocking=False):
        logger.debug("memory consolidation backlog full; dropping turn")
        return

    def _run() -> None:
        try:
            consolidate_memory_now(
                repo,
                embeddings,
                llm,
                tenant_id,
                question,
                answer,
                thread_id=thread_id,
                min_similarity=min_similarity,
            )
        except Exception:  # noqa: BLE001 - never propagate out of background worker
            logger.debug("background memory consolidation failed", exc_info=True)
        finally:
            _QUEUE_SEM.release()

    try:
        _get_executor().submit(_run)
    except Exception:  # noqa: BLE001 - executor shutdown should never break a turn
        _QUEUE_SEM.release()
        logger.debug("memory executor submit failed", exc_info=True)
