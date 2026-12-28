from __future__ import annotations

from doktok_contracts.schemas import MemorySource
from doktok_storage_postgres import (
    Database,
    PostgresChatThreadRepository,
    PostgresLongTermMemoryStore,
)

TENANT_A = "test-mem0-a"
TENANT_B = "test-mem0-b"


def test_vector_crud_search_dimension_guard_and_isolation(db: Database) -> None:
    store = PostgresLongTermMemoryStore(db)
    store.vector_insert(
        TENANT_A,
        "scope-u1",
        [[1, 0, 0, 0]],
        ["v1"],
        [{"data": "Büro München", "category": "profile"}],
    )
    store.vector_insert(
        TENANT_A,
        "scope-u1",
        [[0, 1, 0, 0]],
        ["v2"],
        [{"data": "Other fact", "category": "preference"}],
    )
    # Different embedding dimension (after switching model) must not error vector_dims comparison.
    store.vector_insert(TENANT_A, "scope-u1", [[1, 0, 0]], ["v-dim3"], [{"data": "Different dim"}])

    hits = store.vector_search(TENANT_A, "scope-u1", [1.0, 0.0, 0.0, 0.0], top_k=10)
    assert len(hits) == 2  # v-dim3 skipped by dimension guard
    assert hits[0].id == "v1"
    assert (hits[0].score or 0) > 0.99

    # Accent-insensitive keyword search ("Buro" finds "Büro").
    kw = store.vector_keyword_search(TENANT_A, "scope-u1", "Buro", top_k=5)
    assert any(h.id == "v1" for h in kw)

    # Metadata filter support.
    pref = store.vector_list(TENANT_A, "scope-u1", filters={"category": "preference"})
    assert [h.id for h in pref] == ["v2"]

    # Cross-tenant protection even with exact row id.
    assert store.vector_get(TENANT_B, "v1") is None
    store.vector_delete(TENANT_B, "v1")
    assert store.vector_get(TENANT_A, "v1") is not None

    store.touch_vectors(TENANT_A, ["v1"])
    assert store.vector_get(TENANT_A, "v1").payload["use_count"] == 1  # type: ignore[union-attr]

    store.vector_update(TENANT_A, "v1", payload={"data": "Updated text", "category": "profile"})
    assert store.vector_get(TENANT_A, "v1").payload["data"] == "Updated text"  # type: ignore[union-attr]


def test_history_privacy_and_forget_scope(db: Database) -> None:
    store = PostgresLongTermMemoryStore(db)
    store.vector_insert(TENANT_A, "scope-x", [[1, 0, 0, 0]], ["m-x"], [{"data": "Secret"}])
    store.vector_insert(TENANT_A, "scope-y", [[0, 1, 0, 0]], ["m-y"], [{"data": "Keep me"}])

    store.history_add(TENANT_A, memory_id="m-x", old_memory=None, new_memory="Secret", event="ADD")
    store.history_add(
        TENANT_A, memory_id="m-x", old_memory="Secret", new_memory="New secret", event="UPDATE"
    )
    store.history_add(
        TENANT_A,
        memory_id="m-x",
        old_memory="New secret",
        new_memory=None,
        event="DELETE",
        is_deleted=1,
    )

    rows = store.history_get(TENANT_A, "m-x")
    assert [r["event"] for r in rows] == ["ADD", "UPDATE", "DELETE"]
    assert rows[-1]["old_memory"] is None and rows[-1]["new_memory"] is None

    store.session_save(TENANT_A, "user_id=scope-x", [{"role": "user", "content": "hi"}])
    store.session_save(TENANT_A, "user_id=scope-x", [{"role": "assistant", "content": "hello"}])
    store.session_save(TENANT_A, "user_id=scope-y", [{"role": "user", "content": "other"}])
    last = store.session_last(TENANT_A, "user_id=scope-x", limit=1)
    assert len(last) == 1 and last[0]["content"] == "hello"

    deleted = store.forget_scope(TENANT_A, "scope-x", ["user_id=scope-x"])
    assert deleted == 1
    assert store.history_get(TENANT_A, "m-x") == []
    assert store.session_last(TENANT_A, "user_id=scope-x", limit=10) == []
    # Other user's rows untouched.
    assert store.vector_get(TENANT_A, "m-y") is not None
    assert len(store.session_last(TENANT_A, "user_id=scope-y", limit=10)) == 1


def test_chat_messages_persist_recalled_memory_sources(db: Database) -> None:
    repo = PostgresChatThreadRepository(db)
    th = repo.create_thread(TENANT_A, "Test memories")
    src = MemorySource(id="mem-1", text="Prefers German", score=0.88)
    repo.append_message(TENANT_A, th.id, "assistant", "Hier ist die Antwort.", memories=[src])
    msgs = repo.get_messages(TENANT_A, th.id)
    assert len(msgs) == 1
    assert len(msgs[0].memories) == 1
    assert msgs[0].memories[0].id == "mem-1"
    assert msgs[0].memories[0].text == "Prefers German"


def test_session_last_preserves_batch_and_cross_batch_insert_order(db: Database) -> None:
    store = PostgresLongTermMemoryStore(db)
    scope = "user_id=scope-order"

    # One batch of 8 sharing a single transaction now(): exact 0..7 order and last-2 tail.
    store.session_save(
        TENANT_A,
        scope,
        [{"role": "user", "content": f"msg-{i}"} for i in range(8)],
    )
    assert [m["content"] for m in store.session_last(TENANT_A, scope, limit=8)] == [
        f"msg-{i}" for i in range(8)
    ]
    assert [m["content"] for m in store.session_last(TENANT_A, scope, limit=2)] == [
        "msg-6",
        "msg-7",
    ]

    # Subsequent batches append in order without disturbing earlier messages; other scopes
    # never leak into this window.
    store.session_save(TENANT_A, "user_id=other", [{"role": "user", "content": "other-1"}])
    store.session_save(
        TENANT_A,
        scope,
        [
            {"role": "assistant", "content": "msg-8", "name": "helper"},
            {"role": "system", "content": "ignored system prompt"},
            {"role": "user", "content": "msg-9"},
        ],
    )
    full = store.session_last(TENANT_A, scope, limit=20)
    assert [m["content"] for m in full] == [f"msg-{i}" for i in range(10)]
    assert full[8]["role"] == "assistant" and full[8]["name"] == "helper"


def test_vector_update_always_keeps_owner_user_id_in_payload(db: Database) -> None:
    store = PostgresLongTermMemoryStore(db)
    owner = "scope-owner-1209"
    store.vector_insert(TENANT_A, owner, [[1, 0, 0, 0]], ["v-own"], [{"data": "Original"}])

    # Payload without user_id -> owner id restored from the row's scope_user_id column.
    store.vector_update(TENANT_A, "v-own", payload={"data": "No user key", "category": "fact"})
    hit = store.vector_get(TENANT_A, "v-own")
    assert hit is not None
    assert hit.payload["user_id"] == owner and hit.payload["data"] == "No user key"

    # Payload with a mismatched user_id -> still forced back to the row owner.
    store.vector_update(TENANT_A, "v-own", payload={"data": "Spoofed", "user_id": "attacker"})
    hit2 = store.vector_get(TENANT_A, "v-own")
    assert hit2 is not None and hit2.payload["user_id"] == owner

    # Vector-only update also preserves/enforces payload owner, like InMemory.
    store.vector_update(TENANT_A, "v-own", vector=[0, 1, 0, 0])
    hit3 = store.vector_get(TENANT_A, "v-own")
    assert hit3 is not None and hit3.payload["user_id"] == owner
    assert str(hit3.payload.get("user_id") or "") == owner
    assert str(hit3.payload.get("user_id") or "") != "scope-other"

    # Owner scope search/list finds it; cross-tenant write cannot touch it.
    assert [h.id for h in store.vector_list(TENANT_A, owner)] == ["v-own"]
    store.vector_update(TENANT_B, "v-own", payload={"user_id": "hijack"})
    assert store.vector_get(TENANT_A, "v-own").payload["user_id"] == owner  # type: ignore[union-attr]
