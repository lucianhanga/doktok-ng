from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from doktok_contracts.ports import LongTermMemoryStore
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


def _insert_turn_items(
    store: LongTermMemoryStore,
    scope: str,
    message_id: str,
    thread_id: str,
    *,
    suffix: str = "",
) -> tuple[str, str]:
    auto_id = f"w1-auto-{suffix or uuid.uuid4().hex[:8]}"
    exp_id = f"w1-exp-{suffix or uuid.uuid4().hex[:8]}"
    store.vector_insert(
        TENANT_A,
        scope,
        [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0]],
        [auto_id, exp_id],
        [
            {
                "data": f"Auto preference {auto_id}",
                "category": "preference",
                "origin": "auto",
                "turn_key": f"tk-{message_id}",
                "source_message_id": message_id,
                "thread_id": thread_id,
                "superseded": False,
                "created_at": "2026-12-01T10:00:00+00:00",
            },
            {
                "data": f"Explicit fact {exp_id}",
                "category": "explicit",
                "origin": "explicit",
                "turn_key": f"tk-{message_id}",
                "thread_id": thread_id,
                "superseded": False,
                "created_at": "2026-12-01T10:01:00+00:00",
            },
        ],
    )
    return auto_id, exp_id


def test_pg_store_satisfies_port_and_feedback_suppression_semantics(db: Database) -> None:
    store: LongTermMemoryStore = PostgresLongTermMemoryStore(db)
    assert isinstance(store, LongTermMemoryStore)
    scope, msg, th = "scope-fb", "msg-fb", "th-fb"
    assert store.get_turn_feedback(TENANT_A, scope, msg) == {"rating": None, "suppressed": False}
    assert not store.is_message_turn_suppressed(TENANT_A, scope, msg)

    store.set_turn_rating(TENANT_A, scope, msg, th, "good")
    store.set_turn_suppression(TENANT_A, scope, msg, True, thread_id=th)
    assert store.get_turn_feedback(TENANT_A, scope, msg) == {"rating": "good", "suppressed": True}
    store.set_turn_rating(TENANT_A, scope, msg, th, None)
    assert store.get_turn_feedback(TENANT_A, scope, msg) == {
        "rating": None,
        "suppressed": True,
    }
    store.set_turn_suppression(TENANT_A, scope, msg, False)
    assert store.is_message_turn_suppressed(TENANT_A, scope, msg) is False

    auto_id, exp_id = _insert_turn_items(store, scope, "other-msg", th)
    store.link_turn_explicit_items(TENANT_A, scope, [auto_id, exp_id], msg, "tk-linked")
    linked_exp = store.vector_get(TENANT_A, exp_id)
    linked_auto = store.vector_get(TENANT_A, auto_id)
    assert linked_exp is not None and linked_exp.payload["source_message_id"] == msg
    assert linked_exp.payload["turn_key"] == "tk-linked"
    assert linked_exp.payload["origin"] == "explicit"
    assert linked_auto is not None and linked_auto.payload.get("source_message_id") != msg

    # Explicit boolean False filter emits proper jsonb comparison (not skipped).
    store.vector_insert(
        TENANT_A,
        scope,
        [[0.0, 0.0, 1.0, 0.0]],
        [f"sup-{uuid.uuid4().hex[:8]}"],
        [{"data": "old superseded", "superseded": True}],
    )
    non_sup = store.vector_list(TENANT_A, scope, filters={"superseded": False}, top_k=50)
    assert non_sup
    assert all(h.payload.get("superseded") is False for h in non_sup)


def test_forget_turn_atomic_rolls_back_cleanly_on_injected_failure(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = PostgresLongTermMemoryStore(db)
    scope, msg, th = "scope-rb", "msg-rb", "th-rb"
    auto_id, exp_id = _insert_turn_items(store, scope, msg, th)
    store.set_turn_rating(TENANT_A, scope, msg, th, "good")

    original = store._insert_history_row
    calls = 0

    def failing_insert(conn: Any, tenant_id: str, **kwargs: Any) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("injected failure after first tombstone")
        original(conn, tenant_id, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(store, "_insert_history_row", failing_insert)
        with pytest.raises(RuntimeError, match="injected failure"):
            store.forget_turn_atomic(
                TENANT_A, scope, msg, th, f"tk-{msg}", explicit_memory_ids=[exp_id]
            )

    # Nothing partially deleted, no tombstones, no journal row, prior feedback restored.
    assert store.vector_get(TENANT_A, auto_id) is not None
    assert store.vector_get(TENANT_A, exp_id) is not None
    assert store.history_get(TENANT_A, auto_id) == []
    assert store.history_get(TENANT_A, exp_id) == []
    assert store.get_turn_feedback(TENANT_A, scope, msg) == {"rating": "good", "suppressed": False}
    assert store.get_latest_forget_journal(TENANT_A, scope, msg) is None

    # Also no orphan suppression row when none existed before the failed forget.
    msg2 = f"{msg}-fresh"
    _insert_turn_items(store, scope, msg2, th)

    def always_fail(conn: Any, tenant_id: str, **kwargs: Any) -> None:
        raise RuntimeError("boom")

    with monkeypatch.context() as m:
        m.setattr(store, "_insert_history_row", always_fail)
        with pytest.raises(RuntimeError):
            store.forget_turn_atomic(TENANT_A, scope, msg2, th, f"tk-{msg2}")
    assert store.get_turn_feedback(TENANT_A, scope, msg2) == {"rating": None, "suppressed": False}
    assert not store.is_message_turn_suppressed(TENANT_A, scope, msg2)


def test_forget_and_restore_preserve_provenance_without_embedding_snapshots(db: Database) -> None:
    store = PostgresLongTermMemoryStore(db)
    scope, other_scope, msg, th = "scope-fr", "scope-fr-b", "msg-fr", "th-fr"
    auto_id, exp_id = _insert_turn_items(store, scope, msg, th)
    # Another message's auto item and another principal's item must never be touched.
    other_msg_auto, _ = _insert_turn_items(store, scope, f"{msg}-other", th)
    b_auto, _ = _insert_turn_items(store, other_scope, msg, th)

    token, deleted = store.forget_turn_atomic(
        TENANT_A, scope, msg, th, f"tk-{msg}", "chat_not_good", [exp_id]
    )
    assert len(deleted) == 2
    assert {h.id for h in deleted} == {auto_id, exp_id}
    assert store.get_turn_feedback(TENANT_A, scope, msg) == {"rating": "bad", "suppressed": True}
    assert store.is_message_turn_suppressed(TENANT_A, scope, msg) is True
    assert store.vector_get(TENANT_A, other_msg_auto) is not None
    assert store.vector_get(TENANT_A, b_auto) is not None

    journal = store.get_latest_forget_journal(TENANT_A, scope, msg)
    assert journal is not None and journal["forget_token"] == token
    assert journal["restored_at"] is None and journal["restored_ids"] is None
    for snap in journal["snapshots"]:
        assert "id" in snap and "data" in snap
        assert "vector" not in snap and "embedding" not in snap
    with db.connection() as conn:
        raw_snap = conn.execute(
            "SELECT snapshots FROM chat_turn_memory_forgets WHERE forget_token=%s", (token,)
        ).fetchone()
    assert raw_snap is not None
    assert all("embedding" not in s and "vector" not in s for s in raw_snap[0])

    # Repeated forget on already-empty suppressed turn preserves original unrestored journal.
    token2, deleted2 = store.forget_turn_atomic(TENANT_A, scope, msg, th, f"tk-{msg}")
    assert token2 == token and deleted2 == []
    journal_after_repeat = store.get_latest_forget_journal(TENANT_A, scope, msg)
    assert journal_after_repeat is not None
    assert len(journal_after_repeat["snapshots"]) == 2

    snapshots = journal["snapshots"]
    vectors = [[0.5, 0.5, 0.0, 0.0] for _ in snapshots]
    new_ids = [uuid.uuid5(uuid.NAMESPACE_URL, f"{token}:{s['id']}").hex for s in snapshots]
    r_ids, r_hits, created = store.restore_turn_atomic(
        TENANT_A, scope, msg, vectors, new_ids, "good"
    )
    assert created is True and r_ids == new_ids and {h.id for h in r_hits} == set(new_ids)
    assert not (set(r_ids) & {auto_id, exp_id})
    by_text = {str(h.payload["data"]): h for h in r_hits}
    auto_restored = next(v for k, v in by_text.items() if k.startswith("Auto preference"))
    exp_restored = next(v for k, v in by_text.items() if k.startswith("Explicit fact"))
    assert auto_restored.payload["category"] == "preference"
    assert auto_restored.payload["origin"] == "auto"
    assert auto_restored.payload["source_message_id"] == msg
    assert auto_restored.payload["turn_key"] == f"tk-{msg}"
    assert auto_restored.payload["superseded"] is False
    assert exp_restored.payload["category"] == "explicit"
    assert exp_restored.payload["origin"] == "explicit"
    assert exp_restored.payload["thread_id"] == th
    assert store.get_turn_feedback(TENANT_A, scope, msg) == {"rating": "good", "suppressed": False}
    for rid in r_ids:
        adds = [r for r in store.history_get(TENANT_A, rid) if r["event"] == "ADD"]
        assert len(adds) == 1 and adds[0]["is_deleted"] == 0

    # Sequential repeat restore returns identical IDs, no new rows or duplicate ADD history.
    r_ids2, r_hits2, created2 = store.restore_turn_atomic(
        TENANT_A, scope, msg, vectors, [f"wrong-{i}" for i in range(len(new_ids))], None
    )
    assert created2 is False and r_ids2 == new_ids and len(r_hits2) == 2
    assert r_ids2 == r_ids and store.vector_get(TENANT_A, "wrong-0") is None
    for rid in r_ids:
        adds = [r for r in store.history_get(TENANT_A, rid) if r["event"] == "ADD"]
        assert len(adds) == 1
    assert store.vector_get(TENANT_A, auto_id) is None
    assert store.vector_get(TENANT_A, other_msg_auto) is not None
    assert store.vector_get(TENANT_A, b_auto) is not None


def test_restore_concurrent_and_cross_principal_isolation(db: Database) -> None:
    store = PostgresLongTermMemoryStore(db)
    scope_a, scope_b, msg, th = "scope-ca", "scope-cb", "msg-ca", "th-ca"
    auto_a, exp_a = _insert_turn_items(store, scope_a, msg, th)
    auto_b, _ = _insert_turn_items(store, scope_b, msg, th)

    token_a, _ = store.forget_turn_atomic(
        TENANT_A, scope_a, msg, th, f"tk-{msg}", explicit_memory_ids=[exp_a]
    )
    assert auto_a and token_a

    # User B cannot read journal by token or message, restore it, or delete A's items.
    assert store.get_latest_forget_journal(TENANT_A, scope_b, msg, forget_token=token_a) is None
    assert store.get_latest_forget_journal(TENANT_A, scope_b, msg) is None
    assert store.restore_turn_atomic(
        TENANT_A, scope_b, msg, [[1.0, 0.0, 0.0, 0.0]], ["b-fake-id"], None, token_a
    ) == ([], [], False)
    token_b, deleted_b = store.forget_turn_atomic(
        TENANT_A, scope_b, msg, th, f"tk-{msg}", explicit_memory_ids=[auto_a, exp_a]
    )
    # B's pool never deletes A's ids; B deleted only its own item sharing the same msg id.
    assert token_b != token_a and {h.id for h in deleted_b} == {auto_b}
    assert store.vector_get(TENANT_A, auto_a) is None  # already forgotten by A above
    assert store.get_latest_forget_journal(TENANT_A, scope_a, msg) is not None
    assert store.is_message_turn_suppressed(TENANT_A, scope_a, msg) is True

    journal_a = store.get_latest_forget_journal(TENANT_A, scope_a, msg)
    assert journal_a is not None
    snaps = journal_a["snapshots"]
    vectors = [[1.0, 1.0, 0.0, 0.0] for _ in snaps]
    new_ids = [uuid.uuid5(uuid.NAMESPACE_URL, f"{token_a}:{s['id']}").hex for s in snaps]

    def _do_restore() -> tuple[list[str], int, bool]:
        ids, hits, created = store.restore_turn_atomic(
            TENANT_A, scope_a, msg, vectors, new_ids, None, token_a
        )
        return ids, len(hits), created

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: _do_restore(), range(4)))

    assert {tuple(r[0]) for r in results} == {tuple(new_ids)}
    assert all(r[1] == len(new_ids) for r in results)
    assert sum(1 for r in results if r[2]) == 1
    for nid in new_ids:
        adds = [r for r in store.history_get(TENANT_A, nid) if r["event"] == "ADD"]
        assert len(adds) == 1
    # Explicit snapshot had no source_message_id originally and restores original tags; auto one
    # carries the message tag. All new rows exist live with no duplicates (verified by hits above).
    live_tagged = store.turn_items_by_message(TENANT_A, scope_a, msg)
    assert len(live_tagged) == 1 and live_tagged[0].id in new_ids
    assert all(store.vector_get(TENANT_A, nid) is not None for nid in new_ids)
    assert store.is_message_turn_suppressed(TENANT_A, scope_a, msg) is False

    # Unknown message with no journal restores nothing.
    assert store.restore_turn_atomic(TENANT_A, scope_a, "no-such-msg", [], [], None) == (
        [],
        [],
        False,
    )


def test_turn_items_by_message_and_atomic_deletes_pg(db: Database) -> None:
    store = PostgresLongTermMemoryStore(db)
    scope, th = "scope-items", "th-items"
    for i in range(25):
        store.vector_insert(
            TENANT_A,
            scope,
            [[1.0, 0.0, 0.0, 0.0]],
            [f"item-{i:02d}"],
            [
                {
                    "data": f"fact {i}",
                    "origin": "auto",
                    "source_message_id": "m-cap",
                    "turn_key": "tk-cap",
                    "thread_id": th,
                    "superseded": False,
                    "created_at": f"2026-12-02T10:00:{i:02d}+00:00",
                }
            ],
        )
    store.vector_insert(
        TENANT_A,
        scope,
        [[1.0, 0.0, 0.0, 0.0], [1.0, 0.0, 0.0, 0.0], [1.0, 0.0, 0.0, 0.0]],
        ["leg-1", "leg-other-th", "sup-item"],
        [
            {
                "data": "legacy",
                "origin": "auto",
                "turn_key": "tk-leg",
                "thread_id": th,
                "superseded": False,
            },
            {
                "data": "legacy other th",
                "origin": "auto",
                "turn_key": "tk-leg",
                "thread_id": "th-other",
                "superseded": False,
            },
            {
                "data": "superseded",
                "origin": "auto",
                "source_message_id": "m-cap",
                "superseded": True,
            },
        ],
    )
    capped = store.turn_items_by_message(TENANT_A, scope, "m-cap", limit=20)
    assert len(capped) == 20
    assert all(h.payload.get("source_message_id") == "m-cap" for h in capped)

    leg = store.turn_items_by_message(
        TENANT_A, scope, "m-nonexistent", legacy_turn_key="tk-leg", legacy_thread_id=th
    )
    assert [h.id for h in leg] == ["leg-1"]
    # Fallback not used when legacy args omitted.
    assert store.turn_items_by_message(TENANT_A, scope, "m-nonexistent") == []

    deleted_n = store.delete_turn_auto_items_atomic(
        TENANT_A, scope, message_id="m-cap", turn_key="tk-cap"
    )
    assert deleted_n == 26  # 25 active + 1 previously superseded origin='auto' row for m-cap
    dels = [r for r in store.history_get(TENANT_A, "item-00") if r["event"] == "DELETE"]
    assert len(dels) == 1 and dels[0]["old_memory"] is None and dels[0]["is_deleted"] == 1

    scoped_del = store.delete_items_with_tombstones(
        TENANT_A, ["leg-1", "leg-other-th"], allowed_scope="wrong-scope"
    )
    assert scoped_del == []
    assert store.vector_get(TENANT_A, "leg-1") is not None


def test_forget_scope_wipes_feedback_and_journal_rows(db: Database) -> None:
    store = PostgresLongTermMemoryStore(db)
    scope1, scope2, msg = "scope-wipe-1", "scope-wipe-2", "msg-wipe"
    store.set_turn_rating(TENANT_A, scope1, msg, "th", "bad")
    store.set_turn_rating(TENANT_A, scope2, msg, "th", "good")
    store.forget_turn_atomic(TENANT_A, scope1, msg, "th", "tk-w")
    store.forget_turn_atomic(TENANT_A, scope2, msg, "th", "tk-w")

    store.forget_scope(TENANT_A, scope1, [])
    assert store.get_turn_feedback(TENANT_A, scope1, msg) == {"rating": None, "suppressed": False}
    assert store.get_latest_forget_journal(TENANT_A, scope1, msg) is None
    assert store.get_latest_forget_journal(TENANT_A, scope2, msg) is not None
    assert store.get_turn_feedback(TENANT_A, scope2, msg)["suppressed"] is True


def test_apply_supersessions_atomic_rechecks_edited_and_protected_rows(db: Database) -> None:
    store = PostgresLongTermMemoryStore(db)
    scope = "scope-sup"
    new_id = f"sup-new-{uuid.uuid4().hex[:6]}"
    ids = {
        "auto": f"t-auto-{uuid.uuid4().hex[:6]}",
        "flip": f"t-flip-{uuid.uuid4().hex[:6]}",
        "exp": f"t-exp-{uuid.uuid4().hex[:6]}",
        "exp_cat": f"t-expcat-{uuid.uuid4().hex[:6]}",
        "no_orig": f"t-noorig-{uuid.uuid4().hex[:6]}",
        "other_scope": f"t-osc-{uuid.uuid4().hex[:6]}",
    }
    rows = [
        (
            new_id,
            scope,
            {"data": "New value", "origin": "auto", "category": "profile", "superseded": False},
        ),
        (
            ids["auto"],
            scope,
            {
                "data": "Old auto value",
                "origin": "auto",
                "category": "profile",
                "superseded": False,
            },
        ),
        (
            ids["flip"],
            scope,
            {
                "data": "User edit candidate",
                "origin": "auto",
                "category": "profile",
                "superseded": False,
            },
        ),
        (
            ids["exp"],
            scope,
            {
                "data": "Explicit",
                "origin": "explicit",
                "category": "preference",
                "superseded": False,
            },
        ),
        (
            ids["exp_cat"],
            scope,
            {"data": "Explicit cat", "origin": "auto", "category": "explicit", "superseded": False},
        ),
        (
            ids["no_orig"],
            scope,
            {"data": "Unknown origin", "category": "profile", "superseded": False},
        ),
        (
            ids["other_scope"],
            "scope-other",
            {
                "data": "Other user auto",
                "origin": "auto",
                "category": "profile",
                "superseded": False,
            },
        ),
    ]
    store.vector_insert(TENANT_A, scope, [[0.1, 0.2, 0.3, 0.4]], [new_id], [rows[0][2]])
    store.vector_insert(
        TENANT_A,
        scope,
        [[0.1, 0.2, 0.3, 0.4] for _ in rows[1:6]],
        [r[0] for r in rows[1:6]],
        [r[2] for r in rows[1:6]],
    )
    store.vector_insert(
        TENANT_A, "scope-other", [[0.1, 0.2, 0.3, 0.4]], [ids["other_scope"]], [rows[6][2]]
    )

    # Caller read t_flip as an ordinary auto row; user edits it before apply runs.
    pre_read = store.vector_get(TENANT_A, ids["flip"])
    assert pre_read is not None and pre_read.payload.get("edited_by_user") is None
    with db.connection() as conn:
        conn.execute(
            "UPDATE mem0_memories SET payload = "
            "jsonb_set(payload, '{edited_by_user}', 'true'::jsonb) WHERE id=%s",
            (ids["flip"],),
        )

    targets = dict.fromkeys(ids.values(), "ignored fallback text")
    applied = store.apply_supersessions_atomic(
        TENANT_A, new_id, targets, {"origin": "auto", "category": "profile"}
    )
    assert applied == 1

    old = store.vector_get(TENANT_A, ids["auto"])
    assert (
        old is not None
        and old.payload["superseded"] is True
        and old.payload["superseded_by"] == new_id
    )
    for key in ("flip", "exp", "exp_cat", "no_orig", "other_scope"):
        untouched = store.vector_get(TENANT_A, ids[key])
        assert untouched is not None and untouched.payload.get("superseded") is not True
        assert store.history_get(TENANT_A, ids[key]) == []

    new_row = store.vector_get(TENANT_A, new_id)
    assert new_row is not None and new_row.payload["supersedes"] == [ids["auto"]]
    assert new_row.payload["superseded"] is False
    hist = store.history_get(TENANT_A, ids["auto"])
    assert len(hist) == 1 and hist[0]["event"] == "UPDATE"
    assert hist[0]["old_memory"] == "Old auto value" and hist[0]["new_memory"] == "New value"
    assert hist[0]["is_deleted"] == 0


def test_forget_turn_explicit_ids_require_message_or_thread_link(db: Database) -> None:
    store = PostgresLongTermMemoryStore(db)
    scope, msg, th = "scope-explicit-filter", "msg-explicit-filter", "th-explicit-filter"
    other_th = "th-other-explicit"
    store.vector_insert(
        TENANT_A,
        scope,
        [[1.0, 0.0, 0.0, 0.0]] * 4,
        ["e-linked", "e-unlinked-same-th", "e-other-th", "e-no-th"],
        [
            {
                "data": "linked to msg",
                "origin": "explicit",
                "category": "explicit",
                "source_message_id": msg,
                "thread_id": th,
            },
            {
                "data": "unlinked same thread",
                "origin": "explicit",
                "category": "explicit",
                "thread_id": th,
            },
            {
                "data": "other thread",
                "origin": "explicit",
                "category": "explicit",
                "thread_id": other_th,
            },
            {"data": "no thread untagged", "origin": "explicit", "category": "explicit"},
        ],
    )
    also_exp = ["e-other-th", "e-no-th", "e-linked"]
    _tok, deleted = store.forget_turn_atomic(
        TENANT_A, scope, msg, th, "tk-f", explicit_memory_ids=also_exp
    )
    assert {h.id for h in deleted} == {"e-linked"}
    assert store.vector_get(TENANT_A, "e-unlinked-same-th") is not None
    assert store.vector_get(TENANT_A, "e-other-th") is not None
    assert store.vector_get(TENANT_A, "e-no-th") is not None

    # Unlinked same-thread explicit ID CAN be supplied explicitly; linked-to-other-message cannot.
    store.vector_insert(
        TENANT_A,
        scope,
        [[0.0, 1.0, 0.0, 0.0]],
        ["e-linked-other-msg"],
        [
            {
                "data": "other msg",
                "origin": "explicit",
                "source_message_id": "msg-other",
                "thread_id": th,
            }
        ],
    )
    _t2, deleted2 = store.forget_turn_atomic(
        TENANT_A,
        scope,
        msg,
        th,
        "tk-f",
        explicit_memory_ids=["e-unlinked-same-th", "e-linked-other-msg"],
    )
    assert {h.id for h in deleted2} == {"e-unlinked-same-th"}
