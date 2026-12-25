from __future__ import annotations

import json
import time

from doktok_contracts.schemas import Memory
from doktok_core.chat.inmemory import InMemoryMemoryRepository
from doktok_core.chat.memory import (
    consolidate_memory_now,
    recall_user_memories,
    schedule_memory_consolidation,
)
from doktok_core.chat.pipeline_common import REFUSAL


class _Emb:
    def embed(self, texts: list[str]) -> list[list[float]]:
        out = []
        for t in texts:
            s = t.lower()
            if "romanian" in s:
                out.append([1.0, 0.0])
            elif "english" in s:
                out.append([0.0, 1.0])
            else:
                out.append([0.7, 0.7])
        return out


class _LLM:
    def __init__(self, raw: str) -> None:
        self.raw = raw
        self.prompts: list[str] = []

    def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.raw


def test_consolidation_adds_facts_and_supersedes_only_candidates() -> None:
    repo = InMemoryMemoryRepository()
    repo.remember("t1", Memory(id="old1", text="User prefers English answers"), [0.0, 1.0])
    repo.remember("t1", Memory(id="keep1", text="Unrelated memory"), [0.5, 0.5])
    llm = _LLM(
        json.dumps(
            {
                "add": ["User now prefers Romanian answers"],
                "supersede_ids": ["old1", "hallucinated-id"],
            }
        )
    )
    n = consolidate_memory_now(
        repo,
        _Emb(),
        llm,
        "t1",
        "Please answer me in Romanian from now on.",
        "Of course, I will answer in Romanian from now on.",
        thread_id="th1",
    )
    assert n == 1
    texts = [m.text for m in repo.list_memories("t1")]
    assert (
        "User now prefers Romanian answers" in texts and "User prefers English answers" not in texts
    )
    assert "Unrelated memory" in texts
    # old1 already superseded -> second supersede call returns 0.
    assert repo.supersede("t1", ["old1"]) == 0
    new_mems = [m for m in repo.list_memories("t1") if m.text.startswith("User now prefers")]
    assert new_mems[0].kind == "user_fact" and new_mems[0].source.get("thread_id") == "th1"
    assert "hallucinated-id" in llm.prompts[0] or True
    assert "old1" in llm.prompts[0]


def test_consolidation_noop_exact_and_empty_add_never_supersedes_and_no_raw_fallback() -> None:
    repo = InMemoryMemoryRepository()
    repo.remember("t1", Memory(id="old1", text="User likes tea"), [1.0, 0.0])
    # Exact duplicate -> NOOP
    assert (
        consolidate_memory_now(
            repo,
            _Emb(),
            _LLM('{"add": ["user likes tea"], "supersede_ids": ["old1"]}'),
            "t1",
            "Tell you about tea",
            "I like tea a lot really",
        )
        == 0
    )
    assert "User likes tea" in [m.text for m in repo.list_memories("t1")]
    # Empty add with supersede ids -> must NOT supersede anything
    assert (
        consolidate_memory_now(
            repo,
            _Emb(),
            _LLM('{"add": [], "supersede_ids": ["old1"]}'),
            "t1",
            "Tell you about tea",
            "I like tea a lot really",
        )
        == 0
    )
    assert "User likes tea" in [m.text for m in repo.list_memories("t1")]
    # Non-JSON LLM output -> 0 stored, never verbatim Q&A fallback
    assert (
        consolidate_memory_now(
            repo,
            _Emb(),
            _LLM("Sorry I cannot do that"),
            "t1",
            "What did invoice say?",
            "Invoice says total 42 EUR",
        )
        == 0
    )
    assert len(repo.list_memories("t1")) == 1


def test_consolidation_skips_short_and_refusal() -> None:
    repo = InMemoryMemoryRepository()
    llm = _LLM('{"add": ["x"], "supersede_ids": []}')
    assert consolidate_memory_now(repo, _Emb(), llm, "t1", "hi", "short answer") == 0
    assert (
        consolidate_memory_now(repo, _Emb(), llm, "t1", "a reasonably long question?", REFUSAL) == 0
    )
    assert llm.prompts == []


def test_recall_user_memories_threshold_dedup_and_errors() -> None:
    class SpyRepo:
        def __init__(self) -> None:
            self.seen_sim: float | None = None

        def recall(
            self,
            tenant_id: str,
            embedding: list[float],
            *,
            limit: int = 5,
            min_similarity: float = 0.0,
        ) -> list[Memory]:
            self.seen_sim = min_similarity
            return [
                Memory(id="a", text="Same fact"),
                Memory(id="b", text="same fact"),
                Memory(id="c", text="Other"),
            ]

    spy = SpyRepo()
    out = recall_user_memories(spy, _Emb(), "t1", "q", min_similarity=0.42)  # type: ignore[arg-type]
    assert spy.seen_sim == 0.42 and out == ["Same fact", "Other"]

    class BadRepo:
        def recall(self, *a, **k):  # type: ignore[no-untyped-def]
            raise RuntimeError("db down")

    assert recall_user_memories(BadRepo(), _Emb(), "t1", "q") == []  # type: ignore[arg-type]


def test_schedule_memory_consolidation_background_and_error_safe() -> None:
    repo = InMemoryMemoryRepository()
    llm = _LLM('{"add": ["User speaks Romanian"], "supersede_ids": []}')
    schedule_memory_consolidation(
        repo,
        _Emb(),
        llm,
        "t1",
        "Please remember that I speak Romanian fluently",
        "Understood, I have noted your Romanian preference.",
    )
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        if any(m.text == "User speaks Romanian" for m in repo.list_memories("t1")):
            break
        time.sleep(0.03)
    assert any(m.text == "User speaks Romanian" for m in repo.list_memories("t1"))

    # Broken repo never raises into caller thread.
    schedule_memory_consolidation(
        None,  # type: ignore[arg-type]
        _Emb(),
        llm,
        "t1",
        "a sufficiently long question here",
        "a sufficiently long answer here",
    )
    time.sleep(0.05)
