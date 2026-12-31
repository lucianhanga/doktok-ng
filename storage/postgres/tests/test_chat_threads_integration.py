"""Integration test for chat-thread persistence (test* tenants only, M6.4 #248)."""

from __future__ import annotations

from doktok_contracts.schemas import Citation, RankedChunk, TurnMetrics
from doktok_storage_postgres import Database, PostgresChatThreadRepository

TENANT = "test-a"


def test_ranking_and_metrics_roundtrip_and_thread_totals(db: Database) -> None:
    repo = PostgresChatThreadRepository(db)
    thread = repo.create_thread(TENANT)
    repo.append_message(TENANT, thread.id, "user", "what is the total?")
    repo.append_message(
        TENANT,
        thread.id,
        "assistant",
        "42 [1].",
        ranking=[
            RankedChunk(
                chunk_id="c1",
                document_id="d1",
                retrieval_score=0.9,
                relevance=1.0,
                selected=True,
                cited=True,
            ),
            RankedChunk(chunk_id="c2", document_id="d2", retrieval_score=0.4, selected=False),
        ],
        metrics=TurnMetrics(
            prompt_tokens=100,
            answer_tokens=20,
            reasoning_tokens=5,
            overhead_tokens=10,
            total_ms=1234,
        ),
    )

    messages = repo.get_messages(TENANT, thread.id)
    assistant = messages[1]
    assert len(assistant.ranking) == 2
    assert assistant.ranking[0].selected and assistant.ranking[0].cited
    assert assistant.metrics is not None
    assert assistant.metrics.reasoning_tokens == 5
    assert assistant.metrics.total_tokens == 135  # 100+20+5+10

    listed = repo.list_threads(TENANT)[0]
    assert listed.total_tokens == 135
    assert listed.total_inference_ms == 1234


def test_list_threads_preview_is_first_user_question(db: Database) -> None:
    repo = PostgresChatThreadRepository(db)
    thread = repo.create_thread(TENANT)
    repo.append_message(TENANT, thread.id, "user", "When did Viviana become a German citizen?")
    repo.append_message(TENANT, thread.id, "assistant", "On 14 March 2019 [1].")
    repo.append_message(TENANT, thread.id, "user", "And which page proves it?")
    empty = repo.create_thread(TENANT)

    by_id = {t.id: t for t in repo.list_threads(TENANT)}
    assert by_id[thread.id].preview == "When did Viviana become a German citizen?"
    assert by_id[empty.id].preview is None


def test_thread_roundtrip_messages_and_title(db: Database) -> None:
    repo = PostgresChatThreadRepository(db)
    thread = repo.create_thread(TENANT)
    assert thread.title == "" and thread.message_count == 0

    repo.append_message(TENANT, thread.id, "user", "How many leave days do I get?")
    repo.append_message(TENANT, thread.id, "assistant", "28 days [1].")

    messages = repo.get_messages(TENANT, thread.id)
    assert [(m.role, m.content) for m in messages] == [
        ("user", "How many leave days do I get?"),
        ("assistant", "28 days [1]."),
    ]

    listed = repo.list_threads(TENANT)
    assert len(listed) == 1
    assert listed[0].id == thread.id
    assert listed[0].message_count == 2
    # Title is seeded from the first message.
    assert listed[0].title == "How many leave days do I get?"


def test_rename_sets_manual_title_and_blocks_autoseed(db: Database) -> None:
    repo = PostgresChatThreadRepository(db)
    thread = repo.create_thread(TENANT)

    renamed = repo.update_title(TENANT, thread.id, "Leave policy")
    assert renamed is not None
    assert renamed.title == "Leave policy" and renamed.title_source == "manual"

    # A first message must not overwrite the manual title with the auto-seed.
    repo.append_message(TENANT, thread.id, "user", "How many leave days do I get?")
    assert repo.list_threads(TENANT)[0].title == "Leave policy"

    # Renaming an unknown / other-tenant thread returns None (no cross-tenant write).
    assert repo.update_title(TENANT, "nope", "x") is None
    assert repo.update_title("test-b", thread.id, "hijack") is None


def test_assistant_reasoning_and_citations_roundtrip(db: Database) -> None:
    # Reasoning + source citations must persist so a resumed/reloaded thread re-shows them.
    repo = PostgresChatThreadRepository(db)
    thread = repo.create_thread(TENANT)
    repo.append_message(TENANT, thread.id, "user", "where is my id card?")
    citation = Citation(
        index=1,
        document_id="d1",
        chunk_id="c1",
        original_filename="id.pdf",
        snippet="…",
        relevance=1.0,
    )
    repo.append_message(
        TENANT,
        thread.id,
        "assistant",
        "It is here [1].",
        reasoning="I matched the Personalausweis document.",
        citations=[citation],
    )

    messages = repo.get_messages(TENANT, thread.id)
    assistant = messages[1]
    assert assistant.reasoning == "I matched the Personalausweis document."
    assert [c.document_id for c in assistant.citations] == ["d1"]
    assert assistant.citations[0].relevance == 1.0
    # User turn carries no reasoning/citations.
    assert messages[0].reasoning == "" and messages[0].citations == []


def test_threads_are_tenant_scoped_and_deletable(db: Database) -> None:
    repo = PostgresChatThreadRepository(db)
    mine = repo.create_thread(TENANT)
    other = repo.create_thread("test-b")
    repo.append_message(TENANT, mine.id, "user", "hello")

    assert {t.id for t in repo.list_threads(TENANT)} == {mine.id}
    assert repo.thread_exists(TENANT, mine.id) is True
    assert repo.thread_exists(TENANT, other.id) is False  # cross-tenant invisible

    repo.delete_thread(TENANT, mine.id)
    assert repo.thread_exists(TENANT, mine.id) is False
    assert repo.get_messages(TENANT, mine.id) == []  # messages cascade-deleted


def test_replace_message_with_version_atomic_order_and_cap(db: Database) -> None:
    from psycopg.rows import dict_row

    repo = PostgresChatThreadRepository(db)
    thread = repo.create_thread(TENANT)
    with db.connection() as conn:
        cur = conn.cursor(row_factory=dict_row)
        cols = {
            r["column_name"]: r
            for r in cur.execute(
                "SELECT column_name, is_nullable, column_default FROM information_schema.columns "
                "WHERE table_name = 'chat_messages' "
                "AND column_name IN ('agent_mode', 'previous_answers')"
            ).fetchall()
        }
        assert set(cols) == {"agent_mode", "previous_answers"}
        assert cols["agent_mode"]["is_nullable"] == "YES"
        assert cols["previous_answers"]["is_nullable"] == "NO"
        assert "[]" in str(cols["previous_answers"]["column_default"])

    repo.append_message(TENANT, thread.id, "user", "Find Viviana passport")
    first = repo.append_message(TENANT, thread.id, "assistant", "ans 0", agent_mode="auto")
    tail = repo.append_message(TENANT, thread.id, "user", "this is the german one")

    upd = repo.replace_message_with_version(
        TENANT, thread.id, first.id, content="ans 1", agent_mode="agentic"
    )
    assert upd is not None and upd.previous_answers[0].content == "ans 0"
    assert upd.previous_answers[0].agent_mode == "auto"
    assert upd.previous_answers[0].created_at == first.created_at
    for i in range(2, 13):
        upd = repo.replace_message_with_version(
            TENANT, thread.id, first.id, content=f"ans {i}", agent_mode="agentic"
        )
        assert upd is not None

    assert len(upd.previous_answers) == 9
    assert [v.content for v in upd.previous_answers] == [f"ans {i}" for i in range(3, 12)]
    msgs = repo.get_messages(TENANT, thread.id)
    assert [m.id for m in msgs] == [msgs[0].id, first.id, tail.id]
    assert msgs[1].content == "ans 12" and msgs[1].created_at == first.created_at
    assert repo.replace_message_with_version(TENANT, thread.id, msgs[0].id, content="x") is None
    assert repo.replace_message_with_version("test-other", thread.id, first.id, content="x") is None


def test_message_learning_columns_roundtrip_and_scoped_state(db: Database) -> None:
    from doktok_contracts.ports import ChatThreadRepository

    repo: ChatThreadRepository = PostgresChatThreadRepository(db)
    tenant = "test-learn-cols"
    ta = repo.create_thread(tenant, "A thread", user_id="user-a")
    tb = repo.create_thread(tenant, "B thread", user_id="user-b")

    user_msg = repo.append_message(tenant, ta.id, "user", "question", user_id="user-a")
    assert (
        user_msg.grounded is None
        and user_msg.learning_status is None
        and user_msg.answer_origin is None
    )

    m = repo.append_message(
        tenant,
        ta.id,
        "assistant",
        "answer v1",
        grounded=True,
        learning_status="pending",
        answer_origin="document_rag",
        user_id="user-a",
    )
    assert (
        m.grounded is True and m.learning_status == "pending" and m.answer_origin == "document_rag"
    )

    state = repo.get_message_learning_state(tenant, m.id, user_id="user-a")
    assert state is not None
    assert (state.learning_status, state.answer_origin, state.grounded, state.thread_id) == (
        "pending",
        "document_rag",
        True,
        ta.id,
    )

    # Cross-user and cross-tenant callers see nothing and cannot mutate.
    assert repo.get_message_learning_state(tenant, m.id, user_id="user-b") is None
    assert repo.get_message_learning_state("test-other-tenant", m.id) is None
    assert repo.set_message_learning_status(tenant, m.id, "completed", user_id="user-b") is False
    state_a = repo.get_message_learning_state(tenant, m.id, user_id="user-a")
    assert state_a is not None and state_a.learning_status == "pending"

    assert repo.set_message_learning_status(tenant, m.id, "completed", user_id="user-a") is True
    state_done = repo.get_message_learning_state(tenant, m.id, user_id="user-a")
    assert state_done is not None and state_done.learning_status == "completed"

    # Legacy thread visible to admin is also covered by _access_sql parity.
    legacy = repo.create_thread(tenant, "Legacy", user_id=None)
    lm = repo.append_message(tenant, legacy.id, "assistant", "legacy answer", user_id=None)
    assert repo.get_message_learning_state(tenant, lm.id, user_id="user-b") is None
    assert (
        repo.get_message_learning_state(tenant, lm.id, user_id="admin-1", is_admin=True) is not None
    )

    replaced = repo.replace_message_with_version(
        tenant,
        ta.id,
        m.id,
        content="answer v2",
        grounded=False,
        learning_status="skipped",
        answer_origin="unverified_fallback",
        user_id="user-a",
    )
    assert replaced is not None
    assert (replaced.grounded, replaced.learning_status, replaced.answer_origin) == (
        False,
        "skipped",
        "unverified_fallback",
    )
    assert replaced.previous_answers[-1].grounded is True
    reloaded = {x.id: x for x in repo.get_messages(tenant, ta.id, user_id="user-a")}[m.id]
    assert (reloaded.grounded, reloaded.learning_status, reloaded.answer_origin) == (
        False,
        "skipped",
        "unverified_fallback",
    )
    assert user_msg.learning_status is None and tb.id != ta.id
