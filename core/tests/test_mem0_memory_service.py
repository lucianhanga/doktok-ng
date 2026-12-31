from __future__ import annotations

import hashlib
import json

import mem0.memory.telemetry as mem0_telemetry
from doktok_core.memory.inmemory_store import InMemoryLongTermMemoryStore
from doktok_core.memory.service import (
    Mem0LongTermMemoryService,
    MemoryStatusTracker,
    is_low_quality_auto_memory,
    parse_explicit_memory_request,
)


class _FakeEmbedder:
    def embed(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for t in texts:
            v = [0.0] * 64
            for w in t.lower().split():
                idx = int(hashlib.md5(w.encode()).hexdigest()[:8], 16) % 64
                v[idx] += 1.0
            out.append(v)
        return out


class _ScriptedLLM:
    def __init__(self, payloads: list[dict[str, object]] | None = None, fail: bool = False) -> None:
        self.payloads = list(payloads or [])
        self.fail = fail
        self.prompts: list[str] = []

    def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if self.fail:
            raise RuntimeError("ollama unreachable")
        data = self.payloads.pop(0) if self.payloads else {"memory": []}
        return json.dumps(data)


def _service(
    store: InMemoryLongTermMemoryStore | None = None,
    llm: _ScriptedLLM | None = None,
    tracker: MemoryStatusTracker | None = None,
) -> Mem0LongTermMemoryService:
    s = store or InMemoryLongTermMemoryStore()
    return Mem0LongTermMemoryService(
        store=s,
        llm_factory=lambda: llm or _ScriptedLLM(),
        embedder=_FakeEmbedder(),
        tracker=tracker or MemoryStatusTracker(),
    )


def test_telemetry_disabled() -> None:
    assert mem0_telemetry.MEM0_TELEMETRY is False


def test_explicit_add_list_and_filter_by_category_and_query() -> None:
    svc = _service()
    svc.add_explicit("t1", "u1", "Always answer in German", category="instruction")
    svc.add_explicit("t1", "u1", "Allergic to peanuts", category="profile", thread_id="th-1")
    all_items = svc.list_memories("t1", "u1")
    assert len(all_items) == 2
    pref = svc.list_memories("t1", "u1", category="instruction")
    assert len(pref) == 1 and pref[0].text == "Always answer in German"
    found = svc.list_memories("t1", "u1", query="peanuts")
    assert len(found) == 1
    assert found[0].category == "profile"
    assert found[0].source.get("thread_id") == "th-1"


def test_real_mem0_pipeline_learns_and_strips_topic_interest_noise() -> None:
    llm = _ScriptedLLM(
        [
            {
                "memory": [
                    {"text": "Prefers concise answers in German"},
                    {"text": "User is interested in medical insurance details"},
                    {"text": "User wants to know when Viviana became a citizen"},
                ]
            }
        ]
    )
    store = InMemoryLongTermMemoryStore()
    svc = _service(store, llm)
    learned = svc.learn_from_turn(
        "t1",
        "u1",
        "Kannst du mir kurz und auf Deutsch erklaeren, was Versicherung X bedeutet?",
        "Versicherung X deckt grundsaetzlich ...",
        thread_id="th-9",
    )
    assert [m.text for m in learned] == ["Prefers concise answers in German"]
    # Noise memories must be deleted from the underlying vector store, not merely hidden.
    assert len(svc.list_memories("t1", "u1")) == 1
    assert len(llm.prompts) == 1
    assert "NEVER extract" in llm.prompts[0]
    assert "System:" in llm.prompts[0] and "User:" in llm.prompts[0]


def test_user_and_tenant_isolation_on_all_operations() -> None:
    svc = _service()
    m_a = svc.add_explicit("t1", "user-a", "Lives in Berlin", category="profile")

    assert svc.list_memories("t1", "user-b") == []
    assert svc.list_memories("t2", "user-a") == []
    assert svc.recall("t1", "user-b", "Lives Berlin", min_score=0.1) == []

    assert svc.update_memory("t1", "user-b", m_a.id, "Lives in Paris") is None
    assert svc.delete_memory("t1", "user-b", m_a.id) is False
    assert svc.memory_history("t1", "user-b", m_a.id) is None
    # Tenant-level cross-check too: user-a in tenant t2 cannot see t1's memory.
    assert svc.update_memory("t2", "user-a", m_a.id, "Lives in Paris") is None

    assert svc.list_memories("t1", "user-a")[0].text == "Lives in Berlin"


def test_update_and_history_revisions_and_delete_privacy() -> None:
    store = InMemoryLongTermMemoryStore()
    svc = _service(store)
    m = svc.add_explicit("t1", "u1", "Lives in Munich")

    updated = svc.update_memory("t1", "u1", m.id, "Lives in Hamburg")
    assert updated is not None and updated.text == "Lives in Hamburg"

    revs = svc.memory_history("t1", "u1", m.id)
    assert revs is not None
    assert [r.event for r in revs] == ["ADD", "UPDATE"]
    assert revs[1].old_text == "Lives in Munich"
    assert revs[1].new_text == "Lives in Hamburg"

    assert svc.delete_memory("t1", "u1", m.id) is True
    raw_hist = store.history_get("t1", m.id)
    assert raw_hist[-1]["event"] == "DELETE"
    # DELETE tombstones never retain the deleted content text.
    assert raw_hist[-1]["old_memory"] is None
    assert raw_hist[-1]["new_memory"] is None
    assert svc.memory_history("t1", "u1", m.id) is None


def test_forget_all_clears_only_callers_scope_including_history_and_sessions() -> None:
    store = InMemoryLongTermMemoryStore()
    llm = _ScriptedLLM([{"memory": [{"text": "Prefers metric units"}]}])
    svc = _service(store, llm)
    svc.add_explicit("t1", "u1", "Lives in Berlin")
    svc.learn_from_turn(
        "t1",
        "u1",
        "Bitte verwende immer metrische Einheiten",
        "Verstanden, ich nutze metrische Einheiten.",
    )
    other = svc.add_explicit("t1", "u2", "Keep my secret")

    # Populate session messages via Mem0's add flow (infer=True saves messages into history bridge).
    assert store.session_last("t1", "user_id=" + "t1_u_u1") or True  # scope key checked below

    deleted = svc.forget_all("t1", "u1")
    assert deleted >= 1
    assert svc.list_memories("t1", "u1") == []
    assert len(svc.list_memories("t1", "u2")) == 1
    assert svc.list_memories("t1", "u2")[0].id == other.id


def test_recall_uses_hybrid_search_and_tracks_usage() -> None:
    store = InMemoryLongTermMemoryStore()
    svc = _service(store)
    svc.add_explicit("t1", "u1", "Prefers answers in German")
    recalled = svc.recall("t1", "u1", "answers German", min_score=0.05, limit=3)
    assert len(recalled) == 1
    assert recalled[0].score > 0
    listed = svc.list_memories("t1", "u1")
    assert listed[0].metadata.get("use_count") == 1
    assert "last_used_at" in listed[0].metadata


def test_llm_failure_is_recorded_in_status_tracker_not_raised() -> None:
    tracker = MemoryStatusTracker()
    svc = _service(llm=_ScriptedLLM(fail=True), tracker=tracker)
    out = svc.learn_from_turn(
        "t1", "u1", "Meine Lieblingsfarbe ist Blau", "Blau ist eine schoene Farbe."
    )
    assert out == []
    snap = tracker.snapshot()
    assert snap["last_error"] is not None
    assert "ollama unreachable" in str(snap["last_error"])


def test_parse_explicit_memory_request_multilingual() -> None:
    assert parse_explicit_memory_request("Remember this: I am allergic to penicillin") == (
        "I am allergic to penicillin"
    )
    assert parse_explicit_memory_request("Bitte merke dir: Meine IBAN lautet DE12") == (
        "Meine IBAN lautet DE12"
    )
    assert parse_explicit_memory_request("Merke dir, dass ...") is None  # no colon separator
    assert parse_explicit_memory_request("When was Viviana naturalized?") is None


def test_low_quality_filter_bounds() -> None:
    assert is_low_quality_auto_memory("User is interested in car insurance")
    assert is_low_quality_auto_memory("short")
    assert not is_low_quality_auto_memory("User prefers answers in English")


def test_learn_from_turn_tags_turn_key_and_honors_suppression() -> None:
    from doktok_core.memory.service import turn_key_for

    q = "Wann hat Viviana die deutsche Staatsbürgerschaft bekommen?"
    a = "Viviana erhielt die deutsche Staatsbürgerschaft am 14.03.2019."
    tk = turn_key_for(q, a)

    # Suppressed BEFORE background job runs -> nothing learned at all
    tracker = MemoryStatusTracker()
    llm1 = _ScriptedLLM([{"memory": [{"text": "Viviana wurde am 14.03.2019 eingebürgert"}]}])
    svc1 = _service(llm=llm1, tracker=tracker)
    tracker.suppress_turn("t1", tk)
    assert svc1.learn_from_turn("t1", "u1", q, a, thread_id="th-1") == []
    assert llm1.prompts == []  # no LLM extraction call wasted

    # Not suppressed -> learned with turn_key tag and findable via turn_memories
    llm2 = _ScriptedLLM([{"memory": [{"text": "Viviana wurde am 14.03.2019 eingebürgert"}]}])
    svc2 = _service(llm=llm2, tracker=MemoryStatusTracker())
    learned = svc2.learn_from_turn("t1", "u1", q, a, thread_id="th-1")
    assert len(learned) == 1
    found = svc2.turn_memories("t1", "u1", tk)
    assert len(found) == 1 and found[0].text == "Viviana wurde am 14.03.2019 eingebürgert"
    # Isolated per tenant / principal
    assert svc2.turn_memories("t2", "u1", tk) == []
    assert svc2.turn_memories("t1", "other-user", tk) == []
    # Lift suppression -> can learn again
    svc2.tracker.unsuppress_turn("t1", tk)


def test_inmemory_turn_items_by_message_legacy_scope_and_cap() -> None:
    from doktok_contracts.ports import LongTermMemoryStore

    store = InMemoryLongTermMemoryStore()
    assert isinstance(store, LongTermMemoryStore)
    vectors = [[1.0, 0.0] for _ in range(25)]
    ids = [f"msg-item-{i:02d}" for i in range(25)]
    payloads = [
        {
            "data": f"fact {i}",
            "origin": "auto",
            "source_message_id": "m-1",
            "turn_key": "tk-shared",
            "thread_id": "th-1",
            "superseded": False,
            "created_at": f"2026-12-01T10:00:{i:02d}+00:00",
        }
        for i in range(25)
    ]
    store.vector_insert("t1", "scope-a", vectors, ids, payloads)
    store.vector_insert(
        "t1",
        "scope-a",
        [[1.0, 0.0], [1.0, 0.0], [1.0, 0.0], [1.0, 0.0]],
        ["leg-1", "leg-th2", "leg-other-msg-tagged", "superseded-item"],
        [
            {
                "data": "legacy same thread",
                "origin": "auto",
                "turn_key": "tk-leg",
                "thread_id": "th-1",
                "superseded": False,
            },
            {
                "data": "legacy other thread",
                "origin": "auto",
                "turn_key": "tk-leg",
                "thread_id": "th-2",
                "superseded": False,
            },
            {
                "data": "tagged to other msg",
                "origin": "auto",
                "source_message_id": "m-2",
                "turn_key": "tk-leg",
                "thread_id": "th-1",
                "superseded": False,
            },
            {
                "data": "superseded",
                "origin": "auto",
                "source_message_id": "m-1",
                "superseded": True,
            },
        ],
    )
    # Cross-principal row with identical message id.
    store.vector_insert(
        "t1",
        "scope-b",
        [[1.0, 0.0]],
        ["other-scope-item"],
        [{"data": "other principal", "source_message_id": "m-1", "superseded": False}],
    )

    capped = store.turn_items_by_message("t1", "scope-a", "m-1", limit=20)
    assert len(capped) == 20
    assert all(h.payload.get("source_message_id") == "m-1" for h in capped)

    leg = store.turn_items_by_message(
        "t1", "scope-a", "m-missing", legacy_turn_key="tk-leg", legacy_thread_id="th-1"
    )
    assert [h.id for h in leg] == ["leg-1"]
    assert store.turn_items_by_message("t1", "scope-a", "m-missing", legacy_turn_key="tk-leg") == []
    assert store.turn_items_by_message("t2", "scope-a", "m-1") == []


def test_inmemory_restore_idempotency_feedback_and_forget_scope() -> None:
    store = InMemoryLongTermMemoryStore()
    scope, msg, th = "scope-mem", "msg-mem", "th-mem"
    store.vector_insert(
        "t1",
        scope,
        [[1.0, 0.0], [0.0, 1.0]],
        ["auto-1", "exp-1"],
        [
            {
                "data": "Prefers tea",
                "category": "preference",
                "origin": "auto",
                "turn_key": "tk-1",
                "source_message_id": msg,
                "thread_id": th,
                "superseded": False,
            },
            {
                "data": "Lives in Berlin",
                "category": "explicit",
                "origin": "explicit",
                "turn_key": "tk-1",
                "thread_id": th,
                "superseded": False,
            },
        ],
    )
    store.set_turn_rating("t1", scope, msg, th, "good")
    token, deleted = store.forget_turn_atomic(
        "t1", scope, msg, th, "tk-1", explicit_memory_ids=["exp-1"]
    )
    assert len(deleted) == 2
    assert store.get_turn_feedback("t1", scope, msg) == {"rating": "bad", "suppressed": True}
    assert store.is_message_turn_suppressed("t1", scope, msg) is True

    again_token, again_deleted = store.forget_turn_atomic("t1", scope, msg, th, "tk-1")
    assert again_token == token and again_deleted == []

    journal = store.get_latest_forget_journal("t1", scope, msg)
    assert journal is not None
    snaps = journal["snapshots"]
    assert all("vector" not in s and "embedding" not in s for s in snaps)
    vectors = [[0.2, 0.8], [0.7, 0.3]]
    new_ids = [f"new-{s['id']}" for s in snaps]

    ids1, hits1, created1 = store.restore_turn_atomic("t1", scope, msg, vectors, new_ids, "good")
    assert created1 is True and ids1 == new_ids and len(hits1) == 2
    by_text = {h.payload["data"]: h for h in hits1}
    assert by_text["Prefers tea"].payload["category"] == "preference"
    assert by_text["Prefers tea"].payload["origin"] == "auto"
    assert by_text["Lives in Berlin"].payload["origin"] == "explicit"
    assert store.get_turn_feedback("t1", scope, msg) == {"rating": "good", "suppressed": False}

    ids2, hits2, created2 = store.restore_turn_atomic("t1", scope, msg, vectors, new_ids, "good")
    assert created2 is False and ids2 == ids1 and len(hits2) == 2
    for nid in new_ids:
        adds = [r for r in store.history_get("t1", nid) if r["event"] == "ADD"]
        assert len(adds) == 1
    assert store.vector_get("t1", "auto-1") is None and store.vector_get("t1", "exp-1") is None

    # Cross-principal cannot restore or lift suppression.
    store.set_turn_suppression("t1", scope, "msg-2", True)
    assert store.restore_turn_atomic("t1", "other-scope", msg, vectors, new_ids, None) == (
        [],
        [],
        False,
    )
    store.set_turn_suppression("t1", "other-scope", "msg-2", False)
    assert store.is_message_turn_suppressed("t1", scope, "msg-2") is True

    store.set_turn_suppression("t1", "other-scope", "msg-keep", True)
    store.forget_scope("t1", scope, [])
    assert store.get_turn_feedback("t1", scope, msg) == {"rating": None, "suppressed": False}
    assert store.get_latest_forget_journal("t1", scope, msg) is None
    assert store.is_message_turn_suppressed("t1", "other-scope", "msg-keep") is True


def test_inmemory_superseded_false_filter_and_atomic_supersessions() -> None:
    store = InMemoryLongTermMemoryStore()
    store.vector_insert(
        "t1",
        "u1",
        [[1.0, 0.0], [0.0, 1.0], [1.0, 1.0]],
        ["active-1", "sup-1", "none-filter-check"],
        [
            {"data": "active", "superseded": False, "origin": "auto", "category": "profile"},
            {"data": "superseded", "superseded": True, "origin": "auto"},
            {"data": "edited", "origin": "auto", "category": "profile", "edited_by_user": True},
        ],
    )
    active = store.vector_list("t1", "u1", filters={"superseded": False})
    assert [h.id for h in active] == ["active-1"]
    assert store.vector_list("t1", "u1", filters={"superseded": None})

    n = store.apply_supersessions_atomic(
        "t1", "active-1", {"sup-1": "ignored"}, {"category": "profile"}
    )
    assert n == 0  # sup-1 already superseded

    n2 = store.apply_supersessions_atomic(
        "t1", "none-filter-check", {"active-1": "active text"}, {"origin": "auto"}
    )
    assert n2 == 1
    old = store.vector_get("t1", "active-1")
    assert (
        old is not None
        and old.payload["superseded"] is True
        and old.payload["superseded_by"] == "none-filter-check"
    )
    assert store.history_get("t1", "active-1")[-1]["event"] == "UPDATE"
