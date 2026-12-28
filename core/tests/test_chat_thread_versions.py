from doktok_contracts.schemas import Citation, TraceStep, TurnMetrics
from doktok_core.chat.inmemory import InMemoryChatThreadRepository


def test_inmemory_append_and_replace_message_with_version_order_and_cap() -> None:
    repo = InMemoryChatThreadRepository()
    th = repo.create_thread("t1")
    repo.append_message("t1", th.id, "user", "question")
    first = repo.append_message(
        "t1",
        th.id,
        "assistant",
        "answer 0",
        agent_mode="auto",
        steps=[TraceStep(kind="step", label="legacy")],
    )
    later = repo.append_message("t1", th.id, "user", "later follow-up")

    updated = repo.replace_message_with_version(
        "t1",
        th.id,
        first.id,
        content="answer 1",
        reasoning="r1",
        citations=[Citation(index=1, document_id="d1", chunk_id="c1", snippet="s")],
        metrics=TurnMetrics(prompt_tokens=10),
        steps=[TraceStep(kind="tool", label="search")],
        agent_mode="agentic",
    )
    assert updated is not None
    assert updated.id == first.id and updated.created_at == first.created_at
    assert updated.content == "answer 1" and updated.agent_mode == "agentic"
    assert len(updated.previous_answers) == 1
    assert updated.previous_answers[0].content == "answer 0"
    assert updated.previous_answers[0].agent_mode == "auto"
    assert updated.previous_answers[0].created_at == first.created_at

    for i in range(2, 14):
        updated = repo.replace_message_with_version(
            "t1", th.id, first.id, content=f"answer {i}", agent_mode="deep"
        )
        assert updated is not None

    msgs = repo.get_messages("t1", th.id)
    assert [m.id for m in msgs] == [
        msgs[0].id,
        first.id,
        later.id,
    ]
    assert msgs[2].id == later.id and msgs[2].content == "later follow-up"
    assert len(updated.previous_answers) == 9
    assert [v.content for v in updated.previous_answers] == [f"answer {i}" for i in range(4, 13)]
    assert updated.previous_answers[0].content == "answer 4"


def test_replace_rejects_missing_wrong_role_and_cross_tenant() -> None:
    repo = InMemoryChatThreadRepository()
    th = repo.create_thread("t1")
    user = repo.append_message("t1", th.id, "user", "q", agent_mode="auto")
    assert repo.replace_message_with_version("t1", th.id, user.id, content="x") is None
    assert repo.replace_message_with_version("t1", th.id, "missing", content="x") is None
    other = repo.create_thread("t2")
    assert repo.replace_message_with_version("t2", other.id, user.id, content="x") is None
    reloaded = repo.get_messages("t1", th.id)[0]
    assert reloaded.content == "q" and reloaded.previous_answers == []
