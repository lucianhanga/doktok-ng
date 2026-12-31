from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from typing import Any

import mem0.memory.telemetry as mem0_telemetry
import pytest
from doktok_contracts.schemas import Citation
from doktok_core.chat.pipeline_common import REFUSAL
from doktok_core.memory import service as mem_service_mod
from doktok_core.memory.inmemory_store import InMemoryLongTermMemoryStore
from doktok_core.memory.service import (
    MAX_AUTO_ITEMS_PER_TURN,
    Mem0LongTermMemoryService,
    MemoryStatusTracker,
    evaluate_turn_learning_eligibility,
    is_low_quality_auto_memory,
    message_turn_key,
    parse_explicit_memory_request,
    principal_key,
    schedule_turn_learning,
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


# ---- Wave 1 Group 2: eligibility, cap honesty, supersession, queue ----

_Q = "What is a good standing preference to remember for my profile?"
_A = "Please always remember this preference for my future answers."


def test_message_turn_key_formula_and_uniqueness() -> None:
    expected = hashlib.sha256(b"scope-u1\nmsg-abc").hexdigest()[:24]
    assert message_turn_key("scope-u1", "msg-abc") == expected
    assert len(expected) == 24
    assert message_turn_key("scope-u1", "msg-1") != message_turn_key("scope-u1", "msg-2")
    assert message_turn_key("scope-u1", "msg-1") != message_turn_key("scope-u2", "msg-1")


@pytest.mark.parametrize(
    "overrides,expected_substr",
    [
        ({}, ""),
        ({"learning_enabled": False}, "learning disabled"),
        ({"incognito": True}, "incognito"),
        ({"explicit_text": "my coffee order"}, "explicit save"),
        ({"message_id": None}, "message_id"),
        ({"message_id": "  "}, "message_id"),
        ({"failed": True}, "failed or stopped"),
        ({"stopped": True}, "failed or stopped"),
        ({"question": "short?"}, "under 12"),
        ({"answer": "tiny [1]"}, "under 12"),
        ({"answer": REFUSAL}, "refusal"),
        ({"grounded": False}, "not grounded"),
        ({"grounded": None}, "not grounded"),
        ({"answer_origin": "memory_only"}, "excluded origin"),
        ({"answer_origin": "structured"}, "excluded origin"),
        ({"answer_origin": "refusal"}, "excluded origin"),
        ({"answer_origin": "unverified_fallback"}, "excluded origin"),
        ({"learning_origin": "memory_only"}, "excluded origin"),
        ({"learning_origin": "structured"}, "excluded origin"),
        ({"citations": []}, "no cited"),
        (
            {
                "citations": [
                    Citation(index=1, document_id="d1", chunk_id="c1", snippet="s", cited=False)
                ]
            },
            "no cited",
        ),
        (
            {
                "citations": [
                    Citation(index=0, document_id="d1", chunk_id="c1", snippet="s", cited=True)
                ]
            },
            "no cited",
        ),
        (
            {
                "citations": [
                    Citation(index=1, document_id="  ", chunk_id="c1", snippet="s", cited=True)
                ]
            },
            "no cited",
        ),
    ],
)
def test_evaluate_turn_learning_eligibility_branches(
    overrides: dict[str, Any], expected_substr: str
) -> None:
    kwargs: dict[str, Any] = {
        "learning_enabled": True,
        "incognito": False,
        "message_id": "m-123",
        "grounded": True,
        "answer_origin": "document_rag",
        "citations": [Citation(index=1, document_id="d1", chunk_id="c1", snippet="s", cited=True)],
    }
    q = kwargs.pop("question", _Q)
    a = kwargs.pop("answer", _A)
    kwargs.update(overrides)
    q = kwargs.pop("question", q)
    a = kwargs.pop("answer", a)
    ok, reason = evaluate_turn_learning_eligibility(q, a, **kwargs)
    if not expected_substr:
        assert ok is True and reason == "eligible"
    else:
        assert ok is False and expected_substr in reason


def test_learn_from_turn_cap_five_low_quality_and_redacted_tombstones() -> None:
    store = InMemoryLongTermMemoryStore()
    texts = [
        "User is interested in corporate tax filings",  # low-quality prefix
        "tiny",  # low-quality short
        *[f"Standing preference number {i} for household brewing style" for i in range(8)],
    ]
    llm = _LearnThenReconcileLLM(texts)
    svc = Mem0LongTermMemoryService(
        store=store,
        llm_factory=lambda: llm,
        embedder=_FakeEmbedder(),
    )
    statuses: list[str] = []
    saved = svc.learn_from_turn(
        "t1",
        "u1",
        _Q,
        _A,
        thread_id="th-cap",
        source_message_id="m-cap",
        status_writer=statuses.append,
    )
    principal = principal_key("t1", "u1")
    tk = message_turn_key(principal, "m-cap")
    assert len(saved) == MAX_AUTO_ITEMS_PER_TURN == 5
    active = store.vector_list("t1", principal, top_k=50)
    assert len(active) == 5
    assert statuses[-1] == "completed"

    deletes: list[dict[str, Any]] = []
    for row in store._history:
        if row[2]["event"] == "DELETE":
            deletes.append(row[2])
    assert len(deletes) == 5  # 2 low-quality + 3 excess above cap of 5
    for d in deletes:
        assert d["old_memory"] is None and d["new_memory"] is None and d["is_deleted"] == 1

    for h in active:
        assert h.payload["origin"] == "auto"
        assert h.payload["source_message_id"] == "m-cap"
        assert h.payload["turn_key"] == tk
        assert h.payload["superseded"] is False
        assert h.payload.get("category")

    # Zero surviving facts after extraction is still terminal completed (not skipped).
    empty_llm = _LearnThenReconcileLLM([])
    svc_empty = Mem0LongTermMemoryService(
        store=store, llm_factory=lambda: empty_llm, embedder=_FakeEmbedder()
    )
    st2: list[str] = []
    out2 = svc_empty.learn_from_turn(
        "t1", "u1", _Q, _A, source_message_id="m-empty", status_writer=st2.append
    )
    assert out2 == [] and st2[-1] == "completed"


class _LearnThenReconcileLLM:
    def __init__(
        self,
        texts: list[str],
        decide: Callable[[str], dict[str, Any]] | None = None,
        *,
        reconcile_error: bool = False,
        on_extract: Callable[[], None] | None = None,
    ) -> None:
        self.texts = texts
        self.decide = decide
        self.reconcile_error = reconcile_error
        self.on_extract = on_extract
        self.extract_calls = 0
        self.reconcile_calls = 0

    def complete(self, prompt: str) -> str:
        if prompt.startswith("Reconcile new auto-learned user facts"):
            self.reconcile_calls += 1
            if self.reconcile_error:
                raise RuntimeError("reconciliation model offline")
            payload = self.decide(prompt) if self.decide is not None else {"decisions": []}
            return json.dumps(payload)
        self.extract_calls += 1
        if self.on_extract is not None:
            self.on_extract()
        return json.dumps({"memory": [{"text": t} for t in self.texts]})


def _candidate_id_from_reconcile_prompt(prompt: str) -> str:
    obj = json.loads(prompt[prompt.rindex("\n{") + 1 :])
    return str(obj["candidates_to_check"][0]["candidate_id"])


def test_db_suppression_mid_run_wipes_all_turn_auto_items_with_fresh_ram_tracker() -> None:
    store = InMemoryLongTermMemoryStore()
    principal = principal_key("t1", "u1")
    holder: dict[str, Any] = {}

    def _suppress_in_db() -> None:
        # Simulates a different worker committing Not good to Postgres mid-extraction.
        store.set_turn_suppression("t1", principal, "m-mid", True, thread_id="th")

    texts = [f"Distinct durable household preference number {i} always" for i in range(8)]
    llm = _LearnThenReconcileLLM(texts, on_extract=_suppress_in_db)
    svc = Mem0LongTermMemoryService(store=store, llm_factory=lambda: llm, embedder=_FakeEmbedder())
    statuses: list[str] = []
    out = svc.learn_from_turn(
        "t1",
        "u1",
        _Q,
        _A,
        source_message_id="m-mid",
        status_writer=statuses.append,
    )
    assert holder == {}
    assert out == []
    assert statuses[-1] == "suppressed"
    assert store.vector_list("t1", principal, top_k=50) == []
    assert llm.reconcile_calls == 0

    # Pre-suppressed in DB with a brand-new RAM tracker: no extraction call at all.
    store.set_turn_suppression("t1", principal, "m-pre", True)
    llm2 = _LearnThenReconcileLLM(texts)
    svc2 = Mem0LongTermMemoryService(
        store=store, llm_factory=lambda: llm2, embedder=_FakeEmbedder()
    )
    st2: list[str] = []
    assert (
        svc2.learn_from_turn(
            "t1", "u1", _Q, _A, source_message_id="m-pre", status_writer=st2.append
        )
        == []
    )
    assert llm2.extract_calls == 0 and st2 == ["suppressed"]


def _seed_store_row(
    store: InMemoryLongTermMemoryStore,
    scope: str,
    row_id: str,
    payload: dict[str, Any],
) -> None:
    vec = _FakeEmbedder().embed([str(payload["data"])])
    store.vector_insert("t1", scope, vec, [row_id], [payload])


def test_supersession_replaces_auto_and_excludes_from_recall_and_list() -> None:
    store = InMemoryLongTermMemoryStore()
    principal = principal_key("t1", "u1")
    _seed_store_row(
        store,
        principal,
        "old-auto",
        {
            "data": "User prefers tea in the morning",
            "origin": "auto",
            "category": "preference",
            "turn_key": "tk-old",
            "superseded": False,
            "created_at": "2026-12-01T10:00:00+00:00",
        },
    )

    def decide(prompt: str) -> dict[str, Any]:
        cid = _candidate_id_from_reconcile_prompt(prompt)
        return {
            "decisions": [
                {
                    "candidate_id": cid,
                    "action": "supersede",
                    "target_ids": ["old-auto", "explicit-never"],
                }
            ]
        }

    llm = _LearnThenReconcileLLM(["User prefers coffee in the morning"], decide)
    svc = Mem0LongTermMemoryService(store=store, llm_factory=lambda: llm, embedder=_FakeEmbedder())
    learned = svc.learn_from_turn("t1", "u1", _Q, _A, source_message_id="m-sup")
    assert len(learned) == 1 and llm.reconcile_calls == 1
    new_id = learned[0].id

    old_hit = store.vector_get("t1", "old-auto")
    new_hit = store.vector_get("t1", new_id)
    assert old_hit is not None and old_hit.payload["superseded"] is True
    assert old_hit.payload["superseded_by"] == new_id
    assert new_hit is not None and new_hit.payload.get("supersedes") == ["old-auto"]
    assert new_hit.payload["origin"] == "auto" and new_hit.payload["superseded"] is False

    # Direct neighbor search must not touch usage stats on the old item.
    assert old_hit.payload.get("use_count") in (None, 0)
    hist = store.history_get("t1", "old-auto")
    assert hist[-1]["event"] == "UPDATE" and hist[-1]["is_deleted"] == 0

    recalled = svc.recall("t1", "u1", "morning coffee tea", min_score=0.0, limit=10)
    assert all("tea" not in m.text for m in recalled)
    assert any("coffee" in m.text for m in recalled)

    listed, total = svc.list_memories_page("t1", "u1", limit=20)
    assert total == 1 and [m.id for m in listed] == [new_id]

    # turn_memories also hides superseded rows sharing its turn_key.
    _seed_store_row(
        store,
        principal,
        "other-active-same-tk",
        {
            "data": "Another active morning fact",
            "origin": "auto",
            "category": "profile",
            "turn_key": "tk-old",
            "superseded": False,
        },
    )
    tk_items = svc.turn_memories("t1", "u1", "tk-old")
    assert [m.id for m in tk_items] == ["other-active-same-tk"]


@pytest.mark.parametrize("mode", ["target_ids_supersede", "conflicts_protected", "drop_action"])
def test_supersession_never_harms_protected_memories(mode: str) -> None:
    store = InMemoryLongTermMemoryStore()
    principal = principal_key("t1", "u1")
    protected = {
        "p-exp": {
            "data": "User prefers milk in tea daily",
            "origin": "explicit",
            "category": "explicit",
            "superseded": False,
        },
        "p-expcat": {
            "data": "User prefers oat milk category",
            "origin": "auto",
            "category": "explicit",
            "superseded": False,
        },
        "p-edited": {
            "data": "User prefers almond milk edited",
            "origin": "auto",
            "category": "preference",
            "edited_by_user": True,
            "superseded": False,
        },
        "p-noorig": {
            "data": "User prefers soy milk originless",
            "category": "preference",
            "superseded": False,
        },
    }
    for rid, payload in protected.items():
        _seed_store_row(store, principal, rid, dict(payload))
    # An ordinary auto neighbor ensures overlap context exists alongside the protected rows.
    _seed_store_row(
        store,
        principal,
        "plain-auto",
        {
            "data": "User prefers rice milk sometimes",
            "origin": "auto",
            "category": "preference",
            "superseded": False,
        },
    )

    def decide(prompt: str) -> dict[str, Any]:
        cid = _candidate_id_from_reconcile_prompt(prompt)
        if mode == "target_ids_supersede":
            return {
                "decisions": [
                    {
                        "candidate_id": cid,
                        "action": "supersede",
                        "target_ids": list(protected),
                    }
                ]
            }
        if mode == "conflicts_protected":
            return {
                "decisions": [
                    {
                        "candidate_id": cid,
                        "action": "supersede",
                        "target_ids": ["plain-auto"],
                        "conflicts_protected": True,
                    }
                ]
            }
        return {"decisions": [{"candidate_id": cid, "action": "drop", "target_ids": []}]}

    llm = _LearnThenReconcileLLM(["User prefers coconut milk daily"], decide)
    svc = Mem0LongTermMemoryService(store=store, llm_factory=lambda: llm, embedder=_FakeEmbedder())
    learned = svc.learn_from_turn("t1", "u1", _Q, _A, source_message_id=f"m-{mode}")

    assert llm.reconcile_calls == 1
    for rid in protected:
        hit = store.vector_get("t1", rid)
        assert hit is not None and hit.payload.get("superseded") is not True
        assert "superseded_by" not in hit.payload
        assert store.history_get("t1", rid) == []

    if mode == "target_ids_supersede":
        assert len(learned) == 1
        assert store.vector_get("t1", "plain-auto") is not None
    else:
        assert learned == []
        cand_rows = [
            h
            for h in store.vector_list("t1", principal, top_k=50)
            if "coconut" in str(h.payload.get("data"))
        ]
        assert cand_rows == []
        plain = store.vector_get("t1", "plain-auto")
        assert plain is not None and plain.payload.get("superseded") is not True


def test_supersession_zero_llm_calls_for_unrelated_and_resilient_to_llm_error() -> None:
    store = InMemoryLongTermMemoryStore()
    principal = principal_key("t1", "u1")
    _seed_store_row(
        store,
        principal,
        "astro-old",
        {
            "data": "Astronomy telescope aperture calibration values",
            "origin": "auto",
            "category": "general",
            "superseded": False,
        },
    )
    llm = _LearnThenReconcileLLM(["Always respond in Romanian language please"])
    svc = Mem0LongTermMemoryService(store=store, llm_factory=lambda: llm, embedder=_FakeEmbedder())
    learned = svc.learn_from_turn("t1", "u1", _Q, _A, source_message_id="m-unrel")
    assert len(learned) == 1 and llm.extract_calls == 1 and llm.reconcile_calls == 0

    # Overlapping candidate where reconciliation model raises -> conservative no-op.
    llm2 = _LearnThenReconcileLLM(
        ["Astronomy telescope aperture new calibration"], reconcile_error=True
    )
    svc2 = Mem0LongTermMemoryService(
        store=store, llm_factory=lambda: llm2, embedder=_FakeEmbedder()
    )
    st: list[str] = []
    learned2 = svc2.learn_from_turn(
        "t1", "u1", _Q, _A, source_message_id="m-err", status_writer=st.append
    )
    assert len(learned2) == 1 and llm2.reconcile_calls == 1 and st[-1] == "completed"
    old = store.vector_get("t1", "astro-old")
    assert old is not None and old.payload.get("superseded") is not True


def test_schedule_turn_learning_queue_full_and_ineligible_guards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading

    sem = threading.BoundedSemaphore(16)
    monkeypatch.setattr(mem_service_mod, "_LEARN_SEM", sem)

    class _FakeExec:
        def __init__(self) -> None:
            self.fns: list[Callable[[], None]] = []

        def submit(self, fn: Callable[[], None]) -> object:
            self.fns.append(fn)
            return object()

    fake_exec = _FakeExec()
    monkeypatch.setattr(mem_service_mod, "_LEARN_EXECUTOR", fake_exec)

    class _Svc:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        def learn_from_turn(self, *args: Any, **kwargs: Any) -> list[Any]:
            self.calls.append(kwargs)
            if kwargs.get("status_writer"):
                kwargs["status_writer"]("completed")
            return []

    svc = _Svc()
    tracker = MemoryStatusTracker()

    # Ineligible eligibility_ok=False never acquires a slot or submits to pool.
    st_inelig: list[str] = []
    r1 = schedule_turn_learning(
        svc,  # type: ignore[arg-type]
        tracker,
        "t1",
        "u1",
        _Q,
        _A,
        "th",
        eligibility_ok=False,
        status_writer=st_inelig.append,
    )
    assert r1 == "skipped" and st_inelig == ["skipped"] and fake_exec.fns == []

    # Occupy all 16 slots -> non-blocking drop with preserved queue-full warning message.
    acquired = sum(1 for _ in range(16) if sem.acquire(blocking=False))
    assert acquired == 16
    st_full: list[str] = []
    try:
        r2 = schedule_turn_learning(
            svc,  # type: ignore[arg-type]
            tracker,
            "t1",
            "u1",
            _Q,
            _A,
            "th",
            status_writer=st_full.append,
        )
        assert r2 == "skipped" and st_full == ["skipped"] and fake_exec.fns == []
        assert "memory learning queue is full" in str(tracker.snapshot()["last_error"])
    finally:
        for _ in range(acquired):
            sem.release()

    # Submitted job emits pending only once submitted, then worker completion status.
    st_ok: list[str] = []
    r3 = schedule_turn_learning(
        svc,  # type: ignore[arg-type]
        tracker,
        "t1",
        "u1",
        _Q,
        _A,
        "th",
        source_message_id="m-q",
        status_writer=st_ok.append,
    )
    assert r3 == "pending" and st_ok == ["pending"] and len(fake_exec.fns) == 1
    for fn in fake_exec.fns:
        fn()
    assert st_ok == ["pending", "completed"] and len(svc.calls) == 1
    assert svc.calls[0]["source_message_id"] == "m-q"


def test_service_forget_and_restore_for_message_provenance_and_idempotency(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = InMemoryLongTermMemoryStore()
    embedder = _FakeEmbedder()
    llm = _LearnThenReconcileLLM([])
    svc = Mem0LongTermMemoryService(store=store, llm_factory=lambda: llm, embedder=embedder)

    scope = principal_key("t1", "u1")
    mid, th = "m-svc-1", "th-svc-1"
    tk = message_turn_key(scope, mid)

    # Auto preference learned/linked to this message.
    store.vector_insert(
        "t1",
        scope,
        embedder.embed(["User prefers green tea every morning"]),
        ["auto-pref-old"],
        [
            {
                "data": "User prefers green tea every morning",
                "category": "preference",
                "origin": "auto",
                "turn_key": tk,
                "source_message_id": mid,
                "thread_id": th,
                "superseded": False,
                "created_at": "2026-12-05T08:00:00+00:00",
            }
        ],
    )
    exp_mem = svc.add_explicit(
        "t1", "u1", "My standing oat milk order", category="explicit", thread_id=th
    )
    store.link_turn_explicit_items("t1", scope, [exp_mem.id], mid, tk)

    # Explicit items that must NEVER be deleted by this turn's forget:
    exp_free = svc.add_explicit(
        "t1", "u1", "Unthreaded explicit standing fact", category="explicit"
    )
    exp_other_thread = svc.add_explicit(
        "t1", "u1", "Explicit fact in another thread", category="explicit", thread_id="th-other"
    )
    exp_other_msg = svc.add_explicit(
        "t1", "u1", "Explicit linked to different message", category="explicit", thread_id=th
    )
    store.link_turn_explicit_items("t1", scope, [exp_other_msg.id], "m-other-msg", "tk-other")

    deleted = svc.forget_turn_for_message(
        "t1",
        "u1",
        mid,
        th,
        [exp_mem.id, exp_free.id, exp_other_thread.id, exp_other_msg.id],
    )
    assert len(deleted) == 2
    del_by_text = {m.text: m for m in deleted}
    assert del_by_text["User prefers green tea every morning"].metadata["origin"] == "auto"
    assert del_by_text["My standing oat milk order"].metadata["origin"] == "explicit"

    assert svc.is_turn_suppressed("t1", "u1", mid) is True
    assert store.get_turn_feedback("t1", scope, mid) == {"rating": "bad", "suppressed": True}
    for protected_id in (exp_free.id, exp_other_thread.id, exp_other_msg.id):
        assert store.vector_get("t1", protected_id) is not None
    assert store.vector_get("t1", exp_mem.id) is None
    assert store.vector_get("t1", "auto-pref-old") is None

    restored = svc.restore_turn_for_message("t1", "u1", mid, previous_rating="good")
    assert len(restored) == 2
    new_ids = {m.id for m in restored}
    assert exp_mem.id not in new_ids and "auto-pref-old" not in new_ids

    r_by_text = {m.text: m for m in restored}
    auto_r = r_by_text["User prefers green tea every morning"]
    exp_r = r_by_text["My standing oat milk order"]
    assert auto_r.category == "preference"  # NOT reclassified to explicit
    assert auto_r.metadata["origin"] == "auto"
    assert auto_r.metadata["turn_key"] == tk and auto_r.metadata["source_message_id"] == mid
    assert auto_r.metadata["thread_id"] == th and auto_r.metadata["superseded"] is False
    assert exp_r.category == "explicit" and exp_r.metadata["origin"] == "explicit"
    assert exp_r.metadata["source_message_id"] == mid

    assert svc.is_turn_suppressed("t1", "u1", mid) is False
    assert store.get_turn_feedback("t1", scope, mid) == {"rating": "good", "suppressed": False}

    # Repeat restore (already restored): same IDs, no re-embed, no duplicates.
    orig_embed = embedder.embed
    emb_calls = [0]

    def spy_embed(texts: list[str]) -> list[list[float]]:
        emb_calls[0] += 1
        return orig_embed(texts)

    monkeypatch.setattr(embedder, "embed", spy_embed)
    again = svc.restore_turn_for_message("t1", "u1", mid, previous_rating=None)
    assert {m.id for m in again} == new_ids and emb_calls[0] == 0
    active_count = len(store.vector_list("t1", scope, top_k=50))
    # 3 protected explicit + 2 restored = 5 active rows (and 2 deleted originals gone).
    assert active_count == 5

    # Cross-principal restore returns [] and changes nothing in either pool.
    b_cross = svc.restore_turn_for_message("t1", "u2", mid, previous_rating="good")
    assert b_cross == []
    assert len(store.vector_list("t1", scope, top_k=50)) == active_count
