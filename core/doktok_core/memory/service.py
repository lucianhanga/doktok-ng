"""Long-term memory service built on the Mem0 OSS ``Memory`` engine (ADR-0027, #996).

Design:
- Mem0's real extraction + hybrid retrieval pipeline runs unmodified for its core logic, but ALL
  external boundaries are our own adapters:
  * ``self.llm`` -> ``ChatModelProvider`` port (our Settings-selected model, no-egress there)
    via a factory so each consolidation gets a fresh provider without shared mutable state.
  * ``self.embedding_model`` -> ``EmbeddingProvider`` port (batch native).
  * ``self.vector_store`` -> typed ``LongTermMemoryStore`` port on Postgres/pgvector (dimensionless
    vector column + full-text keyword search -> Mem0's hybrid semantic + BM25 fusion is active).
  * ``self.db`` (history/session messages) -> same ``LongTermMemoryStore`` port on Postgres (no
    SQLite sidecar file, included in our existing pgBackRest/restic backups, content-free DELETEs).
- Telemetry and OSS notices are force-disabled (no PostHog, no GitHub notice-config fetch).
- spaCy model auto-download is hard-disabled via ``spacy_models._load_failed_*`` flags: Mem0's
  lemma/NER helpers then fall back to returning raw text / empty entity lists offline, while our
  Postgres FTS keyword search provides the lexical signal.
"""

from __future__ import annotations

import builtins
import hashlib
import json
import logging
import os
import re
import tempfile
import threading
import uuid
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from doktok_contracts.ports import (
    ChatModelProvider,
    EmbeddingProvider,
    LongTermMemoryService,
    LongTermMemoryStore,
)
from doktok_contracts.schemas import Memory, MemoryRecall, MemoryRevision, VectorHit

from doktok_core.chat.language import is_refusal_text
from doktok_core.chat.pipeline_common import parse_first_json

# Force-disable Mem0 telemetry BEFORE importing mem0 (constant is bound at import time).
os.environ["MEM0_TELEMETRY"] = "false"
os.environ.setdefault("MEM0_DIR", os.path.join(tempfile.gettempdir(), "doktok-mem0"))

import mem0.memory.main as _mem0_main  # noqa: E402
import mem0.utils.spacy_models as _spacy_models  # noqa: E402
from mem0.configs.base import MemoryConfig  # noqa: E402
from mem0.memory import telemetry as _mem0_telemetry  # noqa: E402
from mem0.memory.main import Memory as _Mem0Memory  # noqa: E402

_mem0_telemetry.MEM0_TELEMETRY = False
_mem0_main.MEM0_TELEMETRY = False
_spacy_models._load_failed_full = True
_spacy_models._load_failed_lemma = True

logger = logging.getLogger("doktok.memory.mem0")

_VectorHits = list[VectorHit]

CATEGORIES = ("preference", "profile", "instruction", "explicit", "general")
MAX_AUTO_ITEMS_PER_TURN = 5
_EXCLUDED_LEARNING_ORIGINS = frozenset(
    {"memory_only", "structured", "refusal", "unverified_fallback"}
)
_TOKEN_STOPWORDS = frozenset(
    {
        "that",
        "this",
        "with",
        "from",
        "have",
        "has",
        "been",
        "were",
        "will",
        "would",
        "should",
        "their",
        "they",
        "them",
        "about",
        "user",
        "users",
        "the",
        "and",
        "for",
        "are",
        "not",
    }
)

DEFAULT_MEMORY_INSTRUCTIONS = """Domain rules for a personal document-assistant chatbot:
- Extract ONLY durable facts about the USER as a person, their standing preferences, or standing
  instructions they gave to the assistant (e.g. preferred answer language/format, units, tone,
  recurring constraints, explicit profile facts the user states about themselves).
- NEVER extract "User is interested in ..." / "User wants to know ..." topic summaries of document
  research questions, one-off lookups, or facts belonging to documents/third parties (policy
  numbers, invoice totals, other people's addresses, citizenship dates of relatives, etc.) unless
  the user explicitly states it is their own standing personal data or explicitly asks to remember.
- Write each memory as a short, self-contained statement (max 25 words) in the user's language.
- If the turn contains no lasting preference, instruction, or personal profile fact, return an
  empty memory list.
"""

_TOPIC_INTEREST_PREFIXES = (
    "user is interested in",
    "the user is interested in",
    "user wants to know",
    "the user wants to know",
    "user is curious about",
    "user is asking about",
    "the user is asking about",
)


def principal_key(tenant_id: str, user_id: str | None) -> str:
    """Opaque non-whitespace Mem0 ``user_id`` combining tenant + user principal."""
    raw = f"{tenant_id}:u:{user_id}" if user_id else f"{tenant_id}:tenant"
    return "_".join(raw.split())


def turn_key_for(question: str, answer: str) -> str:
    """Deterministic id for one Q&A turn (matches learn_from_turn's message slicing)."""
    q = (question or "").strip()[:2000]
    a = (answer or "").strip()[:4000]
    return hashlib.sha256(f"{q}\n{a}".encode()).hexdigest()[:24]


def message_turn_key(scope_user_id: str, message_id: str) -> str:
    """Canonical per-principal turn key derived from assistant ``message_id`` (24 hex chars)."""
    return hashlib.sha256(f"{scope_user_id}\n{message_id}".encode()).hexdigest()[:24]


def _citation_field(item: Any, key: str, default: Any = None) -> Any:
    if isinstance(item, dict):
        return item.get(key, default)
    return getattr(item, key, default)


def evaluate_turn_learning_eligibility(
    question: str,
    answer: str,
    *,
    learning_enabled: bool = True,
    incognito: bool = False,
    explicit_text: str | None = None,
    message_id: str | None = None,
    failed: bool = False,
    stopped: bool = False,
    grounded: bool | None = None,
    answer_origin: str | None = None,
    learning_origin: str | None = None,
    citations: Sequence[Any] = (),
    lang: str | None = None,
) -> tuple[bool, str]:
    """Pure auto-learning eligibility check returning ``(eligible, reason)``.

    First two positional args are ``(question, answer)``; all policy inputs are keyword-only:
    ``learning_enabled`` (memory_write/learning toggle), ``incognito``, ``explicit_text``
    (non-None when an explicit Remember command was parsed), ``message_id`` (persisted assistant
    message id — None blocks learning for stateless turns), ``failed``, ``stopped``, ``grounded``
    (must be exactly True), ``answer_origin`` / ``learning_origin`` (either non-None value in
    ``memory_only``/``structured``/``refusal``/``unverified_fallback`` is rejected), ``citations``
    (``Citation`` objects or dicts; needs >=1 with ``cited`` true, ``index`` >=1 and non-blank
    ``document_id``) and ``lang`` for refusal detection.
    """
    if not learning_enabled:
        return False, "learning disabled"
    if incognito:
        return False, "incognito"
    if explicit_text is not None:
        return False, "explicit save command"
    if message_id is None or not str(message_id).strip():
        return False, "missing message_id"
    if failed or stopped:
        return False, "failed or stopped turn"
    q = (question or "").strip()
    a = (answer or "").strip()
    if len(q) < 12 or len(a) < 12:
        return False, "question or answer under 12 chars"
    if is_refusal_text(a, lang):
        return False, "refusal answer"
    if grounded is not True:
        return False, "answer not grounded"
    for origin in (answer_origin, learning_origin):
        if origin is not None and origin in _EXCLUDED_LEARNING_ORIGINS:
            return False, f"excluded origin {origin}"
    for c in citations:
        cited = _citation_field(c, "cited", False)
        idx = _citation_field(c, "index", 0)
        doc = _citation_field(c, "document_id", "")
        if cited and isinstance(idx, int) and idx >= 1 and str(doc or "").strip():
            return True, "eligible"
    return False, "no cited in-range document evidence"


def _lexical_tokens(text: str) -> set[str]:
    return {
        w
        for w in re.findall(r"\w+", (text or "").casefold(), flags=re.UNICODE)
        if len(w) >= 4 and w not in _TOKEN_STOPWORDS
    }


def _is_protected_memory(payload: dict[str, Any]) -> bool:
    return (
        payload.get("origin") != "auto"
        or payload.get("category") == "explicit"
        or bool(payload.get("edited_by_user"))
        or payload.get("superseded") is True
    )


def session_scope_for_principal(principal: str) -> str:
    """Matches Mem0's ``_build_session_scope({"user_id": principal})``."""
    esc = principal.replace("%", "%25").replace("&", "%26").replace("=", "%3D")
    return f"user_id={esc}"


def parse_explicit_memory_request(question: str) -> str | None:
    """Extract text from an explicit memory command ('Remember this: ...', DE/RO variants)."""
    q = " ".join((question or "").split()).strip()
    prefixes = (
        "please remember this:",
        "please remember that:",
        "please remember:",
        "remember this:",
        "remember that:",
        "remember:",
        "merke dir bitte:",
        "merke dir bitte dass",
        "merke dir dass",
        "merke dir:",
        "bitte merke dir:",
        "retine ca:",
        "reține că:",
    )
    low = q.casefold()
    for pref in prefixes:
        if low.startswith(pref):
            rest = q[len(pref) :].strip(" :;—-\t")
            return rest or None
    return None


def is_low_quality_auto_memory(text: str) -> bool:
    t = " ".join((text or "").split())
    if len(t) < 10 or len(t) > 400:
        return True
    low = t.casefold()
    return low.startswith(_TOPIC_INTEREST_PREFIXES)


def classify_memory_category(text: str, *, default: str = "profile") -> str:
    low = text.casefold()
    instruction_words = (
        "always ",
        "never ",
        "do not ",
        "don't ",
        "answer in ",
        "respond in ",
        "immer ",
        "niemals ",
        "antworte ",
        "cite page",
    )
    if any(w in low for w in instruction_words):
        return "instruction"
    pref_words = (
        "prefer",
        "likes ",
        "dislikes ",
        "bevorzugt",
        "lieber",
        "prefers ",
        "wants answers",
    )
    if any(w in low for w in pref_words):
        return "preference"
    return default


class MemoryStatusTracker:
    """Thread-safe health/observability state surfaced in the Memory manager UI."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last_error: str | None = None
        self._last_consolidation_at: datetime | None = None
        self._total_saved: int = 0
        self._suppressed_turns: set[tuple[str, str]] = set()

    def suppress_turn(self, tenant_id: str, turn_key: str) -> None:
        with self._lock:
            self._suppressed_turns.add((tenant_id, turn_key))
            if len(self._suppressed_turns) > 4096:
                self._suppressed_turns = set(list(self._suppressed_turns)[2048:])

    def unsuppress_turn(self, tenant_id: str, turn_key: str) -> None:
        with self._lock:
            self._suppressed_turns.discard((tenant_id, turn_key))

    def is_turn_suppressed(self, tenant_id: str, turn_key: str) -> bool:
        with self._lock:
            return (tenant_id, turn_key) in self._suppressed_turns

    def record_success(self, saved: int) -> None:
        with self._lock:
            self._last_error = None
            self._last_consolidation_at = datetime.now(UTC)
            self._total_saved += max(0, saved)

    def record_error(self, message: str) -> None:
        with self._lock:
            self._last_error = message[:300]
            self._last_consolidation_at = datetime.now(UTC)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "engine": "mem0",
                "last_error": self._last_error,
                "last_consolidation_at": self._last_consolidation_at.isoformat()
                if self._last_consolidation_at
                else None,
                "total_saved": self._total_saved,
            }


class _VectorStoreBridge:
    """Duck-typed adapter from Mem0's ``VectorStoreBase`` calls to ``LongTermMemoryStore``."""

    def __init__(self, store: LongTermMemoryStore, tenant_id: str, scope_user_id: str) -> None:
        self._store = store
        self._tenant = tenant_id
        self._scope = scope_user_id

    def insert(
        self,
        vectors: builtins.list[builtins.list[float]],
        payloads: builtins.list[dict[str, Any]] | None = None,
        ids: builtins.list[str] | None = None,
    ) -> builtins.list[str]:
        vid_list = list(ids or [])
        p_list = list(payloads or [{} for _ in vid_list])
        self._store.vector_insert(self._tenant, self._scope, vectors, vid_list, p_list)
        return vid_list

    def search(
        self,
        query: str,
        vectors: builtins.list[float],
        top_k: int = 5,
        filters: dict[str, Any] | None = None,
    ) -> _VectorHits:
        return self._store.vector_search(
            self._tenant, self._scope, vectors, top_k=top_k, filters=filters
        )

    def keyword_search(
        self, query: str, top_k: int = 5, filters: dict[str, Any] | None = None
    ) -> _VectorHits:
        return self._store.vector_keyword_search(
            self._tenant, self._scope, query, top_k=top_k, filters=filters
        )

    def get(self, vector_id: str) -> VectorHit | None:
        return self._store.vector_get(self._tenant, vector_id)

    def update(
        self,
        vector_id: str,
        vector: builtins.list[float] | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        self._store.vector_update(self._tenant, vector_id, vector=vector, payload=payload)

    def delete(self, vector_id: str) -> None:
        self._store.vector_delete(self._tenant, vector_id)

    def list(
        self, filters: dict[str, Any] | None = None, top_k: int | None = None
    ) -> tuple[_VectorHits, int]:
        items = self._store.vector_list(
            self._tenant, self._scope, top_k=top_k or 10000, filters=filters
        )
        return items, len(items)

    # Unused collection-level lifecycle methods required by Mem0's protocol surface.
    def create_col(self, name: str, vector_size: int, distance: str) -> None:
        return None

    def list_cols(self) -> builtins.list[str]:
        return ["mem0_memories"]

    def delete_col(self) -> None:
        return None

    def col_info(self) -> dict[str, str]:
        return {"name": "mem0_memories"}

    def reset(self) -> None:
        return None


class _HistoryBridge:
    """Duck-typed replacement for Mem0's SQLiteManager, backed by Postgres."""

    def __init__(self, store: LongTermMemoryStore, tenant_id: str) -> None:
        self._store = store
        self._tenant = tenant_id

    def add_history(
        self,
        memory_id: str,
        old_memory: str | None,
        new_memory: str | None,
        event: str,
        *,
        created_at: str | None = None,
        updated_at: str | None = None,
        is_deleted: int = 0,
        actor_id: str | None = None,
        role: str | None = None,
    ) -> None:
        self._store.history_add(
            self._tenant,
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

    def batch_add_history(self, records: list[dict[str, Any]]) -> None:
        self._store.history_batch_add(self._tenant, records)

    def get_history(self, memory_id: str) -> list[dict[str, Any]]:
        return self._store.history_get(self._tenant, memory_id)

    def save_messages(self, messages: list[dict[str, Any]], session_scope: str) -> None:
        self._store.session_save(self._tenant, session_scope, messages)

    def get_last_messages(self, session_scope: str, limit: int = 10) -> list[dict[str, Any]]:
        return self._store.session_last(self._tenant, session_scope, limit)

    def reset(self) -> None:
        return None

    def close(self) -> None:
        return None


class _LLMBridge:
    """Adapts Mem0 ``generate_response(messages, ...)`` to our ``ChatModelProvider`` port."""

    def __init__(self, llm_factory: Callable[[], ChatModelProvider]) -> None:
        self._llm_factory = llm_factory
        self.config = SimpleNamespace(model="doktok-bridge")

    def generate_response(
        self,
        messages: list[dict[str, Any]],
        tools: Any = None,
        tool_choice: str = "auto",
        response_format: Any = None,
        **kwargs: Any,
    ) -> str:
        parts: list[str] = []
        for m in messages:
            role = str(m.get("role") or "user").strip().capitalize()
            content = str(m.get("content") or "")
            parts.append(f"{role}:\n{content}")
        if isinstance(response_format, dict) and response_format.get("type") == "json_object":
            parts.append(
                "ASSISTANT OUTPUT INSTRUCTION: Respond with ONE valid JSON object only. "
                "No markdown code fences, no explanations before or after."
            )
        prompt = "\n\n".join(parts)
        return self._llm_factory().complete(prompt)


class _EmbedderBridge:
    """Adapts Mem0 ``embed``/``embed_batch`` to our ``EmbeddingProvider`` port."""

    def __init__(self, embedder: EmbeddingProvider) -> None:
        self._embedder = embedder
        self.config = SimpleNamespace(embedding_dims=None)

    def embed(self, text: str, memory_action: str | None = None) -> list[float]:
        return self._embedder.embed([text])[0]

    def embed_batch(
        self, texts: Sequence[str], memory_action: str | None = None
    ) -> list[list[float]]:
        if not texts:
            return []
        return self._embedder.embed(list(texts))


def _make_mem0_engine(
    *,
    vector_bridge: _VectorStoreBridge,
    history_bridge: _HistoryBridge,
    llm_bridge: _LLMBridge,
    embedder_bridge: _EmbedderBridge,
    custom_instructions: str,
) -> Any:
    """Build ``mem0.Memory`` with our bridges (skips its SQLite/Qdrant/telemetry init)."""
    config = MemoryConfig(
        vector_store={
            "provider": "pgvector",
            "config": {
                "collection_name": "mem0_memories",
                "connection_string": "postgresql://unused:unused@127.0.0.1:9/unused",
            },
        },
        llm={"provider": "openai", "config": {"model": "doktok-bridge", "api_key": "unused"}},
        embedder={
            "provider": "openai",
            "config": {"model": "doktok-bridge", "api_key": "unused"},
        },
        history_db_path=":memory:",
        version="v1.1",
        custom_instructions=custom_instructions,
    )
    engine: Any = _Mem0Memory.__new__(_Mem0Memory)
    engine.config = config
    engine.embedding_model = embedder_bridge
    engine.vector_store = vector_bridge
    engine.llm = llm_bridge
    engine.db = history_bridge
    engine.collection_name = "mem0_memories"
    engine.api_version = "v1.1"
    engine.custom_instructions = custom_instructions
    engine.reranker = None
    engine._entity_store = None
    return engine


def _as_dt(raw: Any) -> datetime | None:
    if isinstance(raw, datetime):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            return datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


class Mem0LongTermMemoryService(LongTermMemoryService):
    """``LongTermMemoryService`` implemented with Mem0 ``Memory`` over our Postgres stores."""

    def __init__(
        self,
        *,
        store: LongTermMemoryStore,
        llm_factory: Callable[[], ChatModelProvider],
        embedder: EmbeddingProvider,
        custom_instructions: str = DEFAULT_MEMORY_INSTRUCTIONS,
        tracker: MemoryStatusTracker | None = None,
    ) -> None:
        self._store = store
        self._llm_factory = llm_factory
        self._embedder = embedder
        self._custom_instructions = custom_instructions
        self._tracker = tracker or MemoryStatusTracker()

    @property
    def tracker(self) -> MemoryStatusTracker:
        return self._tracker

    def memory_store(self) -> LongTermMemoryStore:
        """Underlying store for atomic turn-cleanup / link operations."""
        return self._store

    def _engine_for(self, tenant_id: str, user_id: str | None) -> tuple[Any, str]:
        principal = principal_key(tenant_id, user_id)
        engine = _make_mem0_engine(
            vector_bridge=_VectorStoreBridge(self._store, tenant_id, principal),
            history_bridge=_HistoryBridge(self._store, tenant_id),
            llm_bridge=_LLMBridge(self._llm_factory),
            embedder_bridge=_EmbedderBridge(self._embedder),
            custom_instructions=self._custom_instructions,
        )
        return engine, principal

    def _owned_hit(self, tenant_id: str, principal: str, memory_id: str) -> VectorHit | None:
        hit = self._store.vector_get(tenant_id, memory_id)
        if hit is None:
            return None
        if str(hit.payload.get("user_id") or "") != principal:
            return None
        return hit

    @staticmethod
    def _to_memory(tenant_id: str, hit: VectorHit, score: float | None = None) -> Memory:
        p = hit.payload or {}
        meta = {k: v for k, v in p.items() if k not in ("data", "hash", "text_lemmatized")}
        created = _as_dt(p.get("created_at"))
        updated = _as_dt(p.get("updated_at"))
        thread_id = p.get("thread_id")
        source = {"thread_id": thread_id} if thread_id else {}
        return Memory(
            id=hit.id,
            kind="user_fact",
            text=str(p.get("data") or ""),
            source=source,
            created_at=created,
            updated_at=updated,
            category=str(p.get("category") or "general"),
            score=score,
            metadata={
                k: v
                for k, v in meta.items()
                if k not in ("user_id", "category", "created_at", "updated_at")
            },
        )

    def recall(
        self,
        tenant_id: str,
        user_id: str | None,
        query: str,
        *,
        limit: int = 5,
        min_score: float = 0.35,
    ) -> list[MemoryRecall]:
        q = (query or "").strip()
        if not q:
            return []
        try:
            engine, principal = self._engine_for(tenant_id, user_id)
            raw = engine.search(
                q,
                top_k=max(1, min(20, limit)),
                filters={"user_id": principal, "superseded": False},
                threshold=min_score,
                rerank=False,
            )
            items = raw.get("results", []) if isinstance(raw, dict) else list(raw)
            out: list[MemoryRecall] = []
            seen: set[str] = set()
            for item in items:
                meta = item.get("metadata") or {}
                if meta.get("superseded") is True or item.get("superseded") is True:
                    continue
                text = str(item.get("memory") or item.get("data") or "").strip()
                key = " ".join(text.casefold().split())
                if not key or key in seen:
                    continue
                seen.add(key)
                cat = str(meta.get("category") or classify_memory_category(text, default="general"))
                out.append(
                    MemoryRecall(
                        id=str(item.get("id") or ""),
                        text=text,
                        score=float(item.get("score") or 0.0),
                        category=cat,
                    )
                )
            out = out[:limit]
            if out:
                try:
                    self._store.touch_vectors(tenant_id, [m.id for m in out if m.id])
                except Exception:  # noqa: BLE001 - usage stats must never break recall
                    logger.debug("memory touch_vectors failed", exc_info=True)
            return out
        except Exception as exc:  # noqa: BLE001 - recall degrades gracefully but is OBSERVABLE
            self._tracker.record_error(str(exc))
            logger.warning("Mem0 memory recall failed: %s", exc)
            return []

    def add_explicit(
        self,
        tenant_id: str,
        user_id: str | None,
        text: str,
        *,
        category: str = "explicit",
        thread_id: str | None = None,
    ) -> Memory:
        clean = " ".join(text.split()).strip()
        if not clean:
            raise ValueError("memory text cannot be empty")
        if len(clean) > 2000:
            raise ValueError("memory text must be at most 2000 characters")
        cat = category if category in CATEGORIES else "explicit"
        metadata: dict[str, Any] = {"category": cat, "origin": "explicit", "superseded": False}
        if thread_id:
            metadata["thread_id"] = thread_id
        engine, principal = self._engine_for(tenant_id, user_id)
        raw = engine.add(
            [{"role": "user", "content": clean}],
            user_id=principal,
            metadata=metadata,
            infer=False,
        )
        items = raw.get("results", []) if isinstance(raw, dict) else []
        if not items:
            raise RuntimeError("memory store did not return an inserted record")
        mid = str(items[0]["id"])
        hit = self._store.vector_get(tenant_id, mid)
        if hit is None:
            raise RuntimeError("inserted memory could not be read back")
        self._tracker.record_success(1)
        return self._to_memory(tenant_id, hit)

    def learn_from_turn(
        self,
        tenant_id: str,
        user_id: str | None,
        question: str,
        answer: str,
        *,
        thread_id: str | None = None,
        source_message_id: str | None = None,
        turn_key: str | None = None,
        learning_origin: str | None = None,
        status_writer: Callable[[str], None] | None = None,
    ) -> list[Memory]:
        """Extract durable user facts in background, enforcing cap, DB suppression and tags.

        ``source_message_id`` links learned items and message ``turn_key`` (``turn_key`` kwarg
        overrides the computed key when supplied). ``learning_origin`` is the answer's origin
        label for exclusion sanity checks. ``status_writer`` receives terminal ``completed``
        (including 0 surviving facts), ``skipped`` (ineligible/error) or ``suppressed``.
        """

        def _status(s: str) -> None:
            if status_writer is not None:
                try:
                    status_writer(s)
                except Exception:  # noqa: BLE001 - status reporting must never break learning
                    logger.debug("memory status_writer failed", exc_info=True)

        q = (question or "").strip()
        a = (answer or "").strip()
        principal = principal_key(tenant_id, user_id)
        legacy_tk = turn_key_for(q, a)
        tk = turn_key or (
            message_turn_key(principal, source_message_id) if source_message_id else legacy_tk
        )

        def _ram_suppressed() -> bool:
            return self._tracker.is_turn_suppressed(
                tenant_id, tk
            ) or self._tracker.is_turn_suppressed(tenant_id, legacy_tk)

        def _db_suppressed() -> bool:
            if not source_message_id:
                return False
            try:
                return self._store.is_message_turn_suppressed(
                    tenant_id, principal, source_message_id
                )
            except Exception:  # noqa: BLE001 - fail closed on suppression store errors
                logger.warning("DB suppression check failed; skipping learning", exc_info=True)
                return True

        def _purge_turn_auto() -> None:
            try:
                self._store.delete_turn_auto_items_atomic(
                    tenant_id, principal, message_id=source_message_id, turn_key=tk
                )
            except Exception:  # noqa: BLE001
                logger.warning("suppressed turn auto cleanup failed", exc_info=True)

        if learning_origin is not None and learning_origin in _EXCLUDED_LEARNING_ORIGINS:
            _status("skipped")
            return []
        if len(q) < 12 or len(a) < 12 or is_refusal_text(a):
            _status("skipped")
            return []
        if _db_suppressed() or _ram_suppressed():
            _purge_turn_auto()
            _status("suppressed")
            return []

        try:
            metadata: dict[str, Any] = {
                "origin": "auto",
                "turn_key": tk,
                "superseded": False,
            }
            if source_message_id:
                metadata["source_message_id"] = source_message_id
            if thread_id:
                metadata["thread_id"] = thread_id
            engine, principal = self._engine_for(tenant_id, user_id)
            raw = engine.add(
                [
                    {"role": "user", "content": q[:2000]},
                    {"role": "assistant", "content": a[:4000]},
                ],
                user_id=principal,
                metadata=metadata,
                infer=True,
            )
            items = raw.get("results", []) if isinstance(raw, dict) else []
            owned: list[tuple[str, str]] = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                mid = str(item.get("id") or "")
                text = str(item.get("memory") or item.get("data") or "").strip()
                if not mid or not text:
                    continue
                hit = self._store.vector_get(tenant_id, mid)
                if hit is None or str(hit.payload.get("user_id") or "") != principal:
                    continue
                p = hit.payload
                if p.get("origin") != "auto":
                    continue
                if p.get("turn_key") != tk and not (
                    source_message_id and p.get("source_message_id") == source_message_id
                ):
                    continue
                owned.append((mid, text))

            low_ids = [mid for mid, text in owned if is_low_quality_auto_memory(text)]
            if low_ids:
                self._store.delete_items_with_tombstones(
                    tenant_id, low_ids, allowed_scope=principal
                )
            good = [(mid, text) for mid, text in owned if not is_low_quality_auto_memory(text)]
            survivors = good[:MAX_AUTO_ITEMS_PER_TURN]
            excess_ids = [mid for mid, _t in good[MAX_AUTO_ITEMS_PER_TURN:]]
            if excess_ids:
                self._store.delete_items_with_tombstones(
                    tenant_id, excess_ids, allowed_scope=principal
                )

            prepared: list[VectorHit] = []
            for mid, text in survivors:
                hit = self._store.vector_get(tenant_id, mid)
                if hit is None:
                    continue
                payload = dict(hit.payload)
                payload.update(
                    {
                        "category": classify_memory_category(text),
                        "origin": "auto",
                        "turn_key": tk,
                        "superseded": False,
                        "user_id": principal,
                    }
                )
                if source_message_id:
                    payload["source_message_id"] = source_message_id
                self._store.vector_update(tenant_id, mid, payload=payload)
                prepared.append(VectorHit(id=mid, payload=payload))

            if _db_suppressed() or _ram_suppressed():
                _purge_turn_auto()
                _status("suppressed")
                return []

            active_hits = self._reconcile_supersessions(tenant_id, principal, prepared)

            if _db_suppressed() or _ram_suppressed():
                _purge_turn_auto()
                _status("suppressed")
                return []

            saved: list[Memory] = []
            for h in active_hits:
                live = self._store.vector_get(tenant_id, h.id)
                if live is None or live.payload.get("superseded") is True:
                    continue
                if (
                    live.payload.get("origin") != "auto"
                    or str(live.payload.get("user_id") or "") != principal
                ):
                    continue
                saved.append(self._to_memory(tenant_id, live))
            self._tracker.record_success(len(saved))
            _status("completed")
            return saved
        except Exception as exc:  # noqa: BLE001 - background learning must not break the turn
            self._tracker.record_error(str(exc))
            logger.warning("Mem0 memory consolidation failed: %s", exc)
            _status("skipped")
            return []

    def _reconcile_supersessions(
        self, tenant_id: str, principal: str, candidates: list[VectorHit]
    ) -> list[VectorHit]:
        """One background reconciliation pass (D5): server-allowlisted auto targets only.

        Protected memories are never superseded or deleted. LLM/parse failures are a no-op.
        Returns live, non-superseded candidate hits that survived any ``drop`` decisions.
        """
        if not candidates:
            return candidates
        contexts: list[dict[str, Any]] = []
        allowed_by_cand: dict[str, dict[str, str]] = {}
        protected_map: dict[str, dict[str, Any]] = {}
        for cand in candidates:
            text = str(cand.payload.get("data") or "").strip()
            ccat = str(cand.payload.get("category") or classify_memory_category(text))
            if not text:
                continue
            try:
                vec = self._embedder.embed([text])[0]
                neighbors = self._store.vector_search(
                    tenant_id, principal, vec, top_k=8, filters={"user_id": principal}
                )
            except Exception:  # noqa: BLE001 - neighbor search failure skips this candidate
                logger.debug("supersession neighbor search failed", exc_info=True)
                continue
            c_tokens = _lexical_tokens(text)
            targets: list[dict[str, Any]] = []
            allowed_targets: dict[str, str] = {}
            for nb in neighbors:
                if nb.id == cand.id or nb.payload.get("superseded") is True:
                    continue
                if str(nb.payload.get("user_id") or "") != principal:
                    continue
                p = nb.payload
                t_text = str(p.get("data") or "").strip()
                if not t_text:
                    continue
                if _is_protected_memory(p):
                    protected_map.setdefault(
                        nb.id, {"id": nb.id, "category": p.get("category"), "text": t_text}
                    )
                    continue
                tcat = str(p.get("category") or "profile")
                same_cat = bool(ccat) and tcat == ccat
                shared = bool(c_tokens & _lexical_tokens(t_text))
                if not (same_cat or shared):
                    continue
                targets.append({"id": nb.id, "text": t_text})
                allowed_targets[nb.id] = t_text
            if targets:
                contexts.append(
                    {
                        "candidate_id": cand.id,
                        "candidate_category": ccat,
                        "candidate_text": text,
                        "auto_targets": targets,
                    }
                )
                allowed_by_cand[cand.id] = allowed_targets

        if not contexts:
            return candidates

        prompt = (
            "Reconcile new auto-learned user facts against nearby prior auto facts and protected "
            "user-managed memories. Return ONE JSON object only: "
            '{"decisions": [{"candidate_id": "...", "action": "keep"|"supersede"|"drop", '
            '"target_ids": ["..."], "conflicts_protected": true|false}]}. '
            "Use 'supersede' with target_ids of contradictory prior AUTO facts replaced by "
            "the new candidate. Use 'drop' (or conflicts_protected=true) when the new "
            "candidate contradicts a protected explicit/user-edited memory. Never list "
            "protected memories in target_ids.\n"
            + json.dumps(
                {
                    "candidates_to_check": contexts,
                    "protected_memories": list(protected_map.values())[:30],
                },
                ensure_ascii=False,
            )
        )
        try:
            raw = self._llm_factory().complete(prompt)
            parsed = parse_first_json(raw)
        except Exception as exc:  # noqa: BLE001 - reconciliation errors never fail learning
            logger.debug("memory reconciliation LLM failed (no-op): %s", exc)
            return candidates
        if not isinstance(parsed, dict) or not isinstance(parsed.get("decisions"), list):
            return candidates

        cand_ids = {h.id for h in candidates}
        dropped: set[str] = set()
        for dec in parsed["decisions"]:
            if not isinstance(dec, dict):
                continue
            cand_id = str(dec.get("candidate_id") or "")
            if cand_id not in cand_ids or cand_id in dropped:
                continue
            action = str(dec.get("action") or "keep").strip().lower()
            try:
                if action == "drop" or dec.get("conflicts_protected") is True:
                    cand_hit = self._owned_hit(tenant_id, principal, cand_id)
                    expected_tk = next(
                        (h.payload.get("turn_key") for h in candidates if h.id == cand_id), None
                    )
                    if (
                        cand_hit is not None
                        and cand_hit.payload.get("origin") == "auto"
                        and cand_hit.payload.get("turn_key") == expected_tk
                    ):
                        self._store.delete_items_with_tombstones(
                            tenant_id, [cand_id], allowed_scope=principal
                        )
                        dropped.add(cand_id)
                elif action == "supersede":
                    raw_tids = dec.get("target_ids")
                    tids_list = raw_tids if isinstance(raw_tids, list) else []
                    allowed = allowed_by_cand.get(cand_id, {})
                    valid = list(dict.fromkeys(str(t) for t in tids_list if str(t) in allowed))
                    if valid:
                        old_map = {t: allowed[t] for t in valid}
                        self._store.apply_supersessions_atomic(
                            tenant_id,
                            cand_id,
                            old_map,
                            {"origin": "auto", "superseded": False},
                        )
            except Exception as exc:  # noqa: BLE001 - keep learning resilient per decision
                logger.debug("supersession decision apply failed: %s", exc)
                continue

        out: list[VectorHit] = []
        for h in candidates:
            if h.id in dropped:
                continue
            live = self._store.vector_get(tenant_id, h.id)
            if live is not None and live.payload.get("superseded") is not True:
                out.append(live)
        return out

    def forget_turn_for_message(
        self,
        tenant_id: str,
        user_id: str | None,
        message_id: str,
        thread_id: str | None = None,
        explicit_memory_ids: list[str] | None = None,
    ) -> list[Memory]:
        """Atomically suppress and delete this principal's turn auto + verified explicit items.

        Returns deleted ``Memory`` snapshots preserving original category and metadata tags
        (``origin``, ``turn_key``, ``source_message_id``, ``thread_id``). Server journal row is
        persisted by the store in the same transaction for Undo restore.
        """
        scope = principal_key(tenant_id, user_id)
        tk = message_turn_key(scope, message_id)
        _token, deleted_hits = self._store.forget_turn_atomic(
            tenant_id,
            scope,
            message_id,
            thread_id,
            tk,
            "chat_not_good",
            list(explicit_memory_ids or []),
        )
        try:
            self._tracker.suppress_turn(tenant_id, tk)
        except Exception:  # noqa: BLE001 - RAM mirror optional; DB suppression authoritative
            logger.debug("RAM suppress mirror failed", exc_info=True)
        return [self._to_memory(tenant_id, h) for h in deleted_hits]

    def restore_turn_for_message(
        self,
        tenant_id: str,
        user_id: str | None,
        message_id: str,
        previous_rating: str | None = None,
        forget_token: str | None = None,
    ) -> list[Memory]:
        """Idempotently restore the target (or latest) server-journal row for this caller's pool.

        Computes embeddings OUTSIDE the DB transaction and deterministic UUID5 IDs from
        ``f"{forget_token}:{old_id}"``. Already-restored rows are returned without re-embedding
        or creating duplicates. No matching journal for this principal -> returns ``[]`` and
        changes nothing (cross-principal safe).
        """
        scope = principal_key(tenant_id, user_id)
        journal = self._store.get_latest_forget_journal(
            tenant_id, scope, message_id, forget_token=forget_token
        )
        if journal is None:
            return []
        token = str(journal["forget_token"])
        if journal.get("restored_at") is not None:
            _ids, hits, _created = self._store.restore_turn_atomic(
                tenant_id, scope, message_id, [], [], previous_rating, token
            )
            return [self._to_memory(tenant_id, h) for h in hits]

        snaps = [dict(s) for s in (journal.get("snapshots") or [])]
        texts = [str(s.get("data") or "") for s in snaps]
        vectors = self._embedder.embed(texts) if texts else []
        new_ids = [uuid.uuid5(uuid.NAMESPACE_URL, f"{token}:{s['id']}").hex for s in snaps]
        _rids, hits, _created = self._store.restore_turn_atomic(
            tenant_id, scope, message_id, vectors, new_ids, previous_rating, token
        )
        try:
            self._tracker.unsuppress_turn(tenant_id, message_turn_key(scope, message_id))
        except Exception:  # noqa: BLE001
            logger.debug("RAM unsuppress mirror failed", exc_info=True)
        return [self._to_memory(tenant_id, h) for h in hits]

    def is_turn_suppressed(self, tenant_id: str, user_id: str | None, message_id: str) -> bool:
        """DB-backed durable suppression flag for this principal's message (restart-safe)."""
        scope = principal_key(tenant_id, user_id)
        return self._store.is_message_turn_suppressed(tenant_id, scope, message_id)

    def turn_memories(self, tenant_id: str, user_id: str | None, turn_key: str) -> list[Memory]:
        principal = principal_key(tenant_id, user_id)
        hits = self._store.vector_list(
            tenant_id, principal, filters={"turn_key": turn_key}, top_k=20
        )
        return [
            self._to_memory(tenant_id, h)
            for h in hits
            if str(h.payload.get("data") or "").strip() and h.payload.get("superseded") is not True
        ]

    def list_memories(
        self,
        tenant_id: str,
        user_id: str | None,
        *,
        query: str | None = None,
        category: str | None = None,
        limit: int = 200,
    ) -> list[Memory]:
        items, _ = self.list_memories_page(
            tenant_id, user_id, query=query, category=category, limit=limit
        )
        return items

    def list_memories_page(
        self,
        tenant_id: str,
        user_id: str | None,
        *,
        query: str | None = None,
        category: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> tuple[list[Memory], int]:
        engine, principal = self._engine_for(tenant_id, user_id)
        top_k = min(max((offset + limit) * 2, 500), 100_000)
        raw = engine.get_all(filters={"user_id": principal, "superseded": False}, top_k=top_k)
        items = raw.get("results", []) if isinstance(raw, dict) else list(raw)
        needle = (query or "").strip().casefold()
        out: list[Memory] = []
        for item in items:
            meta = item.get("metadata") or {}
            if meta.get("superseded") is True or item.get("superseded") is True:
                continue
            text = str(item.get("memory") or "")
            cat = str(meta.get("category") or classify_memory_category(text, default="general"))
            if category and category != "all" and cat != category:
                continue
            if needle and needle not in text.casefold():
                continue
            created = _as_dt(item.get("created_at"))
            updated = _as_dt(item.get("updated_at"))
            source = {"thread_id": meta["thread_id"]} if meta.get("thread_id") else {}
            out.append(
                Memory(
                    id=str(item.get("id") or ""),
                    kind="user_fact",
                    text=text,
                    source=source,
                    created_at=created,
                    updated_at=updated,
                    category=cat,
                    metadata={k: v for k, v in meta.items() if k not in ("thread_id", "category")},
                )
            )
        out.sort(
            key=lambda m: (m.created_at or datetime.min.replace(tzinfo=UTC)).isoformat(),
            reverse=True,
        )
        return out[offset : offset + limit], len(out)

    def get_memory(self, tenant_id: str, user_id: str | None, memory_id: str) -> Memory | None:
        _engine, principal = self._engine_for(tenant_id, user_id)
        hit = self._owned_hit(tenant_id, principal, memory_id)
        return self._to_memory(tenant_id, hit) if hit is not None else None

    def update_memory(
        self, tenant_id: str, user_id: str | None, memory_id: str, text: str
    ) -> Memory | None:
        clean = " ".join(text.split()).strip()
        if not clean or len(clean) > 2000:
            raise ValueError("memory text must be between 1 and 2000 characters")
        engine, principal = self._engine_for(tenant_id, user_id)
        if self._owned_hit(tenant_id, principal, memory_id) is None:
            return None
        cat = classify_memory_category(clean, default="profile")
        engine.update(memory_id, text=clean, metadata={"category": cat, "edited_by_user": True})
        hit = self._store.vector_get(tenant_id, memory_id)
        if hit is None:
            return None
        return self._to_memory(tenant_id, hit)

    def delete_memory(self, tenant_id: str, user_id: str | None, memory_id: str) -> bool:
        engine, principal = self._engine_for(tenant_id, user_id)
        if self._owned_hit(tenant_id, principal, memory_id) is None:
            return False
        engine.delete(memory_id)
        return True

    def forget_all(self, tenant_id: str, user_id: str | None) -> int:
        principal = principal_key(tenant_id, user_id)
        scope = session_scope_for_principal(principal)
        # Also include a plain non-escaped fallback session key if principal had no delimiters.
        scopes = list({scope, f"user_id={principal}"})
        count = self._store.forget_scope(tenant_id, principal, scopes)
        self._tracker.record_success(0)
        return count

    def memory_history(
        self, tenant_id: str, user_id: str | None, memory_id: str
    ) -> list[MemoryRevision] | None:
        _engine, principal = self._engine_for(tenant_id, user_id)
        if self._owned_hit(tenant_id, principal, memory_id) is None:
            return None
        rows = self._store.history_get(tenant_id, memory_id)
        return [
            MemoryRevision(
                id=str(r.get("id") or ""),
                memory_id=memory_id,
                old_text=r.get("old_memory"),
                new_text=r.get("new_memory"),
                event=str(r.get("event") or ""),
                created_at=_as_dt(r.get("created_at")),
                updated_at=_as_dt(r.get("updated_at")),
                is_deleted=bool(r.get("is_deleted")),
            )
            for r in rows
        ]


# ---- Background turn consolidation (bounded, non-blocking, observable) ----

_LEARN_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="mem0-learn")
_LEARN_SEM = threading.BoundedSemaphore(16)


def schedule_turn_learning(
    service: LongTermMemoryService,
    tracker: MemoryStatusTracker,
    tenant_id: str,
    user_id: str | None,
    question: str,
    answer: str,
    thread_id: str | None,
    *,
    source_message_id: str | None = None,
    turn_key: str | None = None,
    eligibility_ok: bool = True,
    learning_origin: str | None = None,
    status_writer: Callable[[str], None] | None = None,
) -> str:
    """Queue Mem0 turn learning on the 2-worker/16-slot bounded pool; return initial status.

    First 7 positional args are unchanged. DB suppression and ``eligibility_ok`` are checked
    before semaphore acquire and again on the worker. ``status_writer`` receives ``pending``
    only once submitted, ``skipped`` on drop/ineligible, ``suppressed`` when DB-suppressed;
    worker terminal status is reported by ``learn_from_turn``.
    """
    store: Any = None
    store_getter = getattr(service, "memory_store", None)
    if callable(store_getter):
        try:
            store = store_getter()
        except Exception:  # noqa: BLE001 - legacy test doubles
            store = None
    principal = principal_key(tenant_id, user_id)
    tk = turn_key or (
        message_turn_key(principal, source_message_id)
        if source_message_id
        else turn_key_for(question or "", answer or "")
    )

    def _status(s: str) -> None:
        if status_writer is not None:
            try:
                status_writer(s)
            except Exception:  # noqa: BLE001 - status repo hiccups never break scheduling
                logger.debug("schedule status_writer failed", exc_info=True)

    def _db_suppressed() -> bool:
        if not source_message_id or store is None:
            return False
        checker = getattr(store, "is_message_turn_suppressed", None)
        if not callable(checker):
            return False
        try:
            return bool(checker(tenant_id, principal, source_message_id))
        except Exception:  # noqa: BLE001
            logger.debug("scheduler DB suppression check failed", exc_info=True)
            return False

    def _ram_suppressed() -> bool:
        try:
            return bool(
                tracker.is_turn_suppressed(tenant_id, tk)
                or tracker.is_turn_suppressed(tenant_id, turn_key_for(question or "", answer or ""))
            )
        except Exception:  # noqa: BLE001 - non-tracker test doubles
            return False

    q = (question or "").strip()
    a = (answer or "").strip()
    if (
        not eligibility_ok
        or len(q) < 12
        or len(a) < 12
        or is_refusal_text(a)
        or (learning_origin is not None and learning_origin in _EXCLUDED_LEARNING_ORIGINS)
    ):
        _status("skipped")
        return "skipped"
    if _db_suppressed() or _ram_suppressed():
        _status("suppressed")
        return "suppressed"
    if not _LEARN_SEM.acquire(blocking=False):
        tracker.record_error("memory learning queue is full; skipped background save")
        logger.warning("memory learning backlog full; dropping turn for tenant %s", tenant_id)
        _status("skipped")
        return "skipped"

    start_gate = threading.Event()

    def _run() -> None:
        start_gate.wait(timeout=5.0)
        try:
            if _db_suppressed() or _ram_suppressed():
                if store is not None and hasattr(store, "delete_turn_auto_items_atomic"):
                    try:
                        store.delete_turn_auto_items_atomic(
                            tenant_id, principal, message_id=source_message_id, turn_key=tk
                        )
                    except Exception:  # noqa: BLE001
                        logger.debug("worker pre-extraction cleanup failed", exc_info=True)
                _status("suppressed")
                return
            service.learn_from_turn(
                tenant_id,
                user_id,
                q,
                a,
                thread_id=thread_id,
                source_message_id=source_message_id,
                turn_key=tk,
                learning_origin=learning_origin,
                status_writer=status_writer,
            )
        except Exception as exc:  # noqa: BLE001 - never propagate in background worker
            tracker.record_error(str(exc))
            logger.warning("background memory learning crashed: %s", exc, exc_info=True)
            _status("skipped")
        finally:
            _LEARN_SEM.release()

    try:
        _LEARN_EXECUTOR.submit(_run)
    except Exception as exc:  # noqa: BLE001
        _LEARN_SEM.release()
        start_gate.set()
        tracker.record_error(str(exc))
        logger.warning("memory learning submit failed: %s", exc)
        _status("skipped")
        return "skipped"
    _status("pending")
    start_gate.set()
    return "pending"
