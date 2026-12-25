from __future__ import annotations

from doktok_contracts.schemas import Memory
from doktok_core.chat.inmemory import InMemoryMemoryRepository


def test_inmemory_recall_min_similarity_and_supersede() -> None:
    repo = InMemoryMemoryRepository()
    repo.remember("t1", Memory(id="m1", text="near"), [1.0, 0.0])
    repo.remember("t1", Memory(id="m2", text="far"), [0.0, 1.0])
    got = repo.recall("t1", [1.0, 0.0], limit=5, min_similarity=0.5)
    assert [m.id for m in got] == ["m1"]
    assert repo.supersede("t1", ["m1", "nonexistent"]) == 1
    assert [m.id for m in repo.recall("t1", [1.0, 0.0], limit=5, min_similarity=0.0)] == ["m2"]
    assert repo.supersede("t1", ["m1"]) == 0
    assert repo.supersede("t2", ["m2"]) == 0  # cross-tenant no-op
