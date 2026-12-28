from datetime import UTC, datetime

from doktok_contracts.schemas import (
    ChatAnswerVersion,
    ChatEvent,
    ChatMessage,
    ChatRequest,
    Citation,
    TraceStep,
)


def test_chat_answer_version_coerces_legacy_steps_and_defaults() -> None:
    v = ChatAnswerVersion.model_validate({"content": "old answer", "steps": ["legacy step"]})
    assert v.reasoning == ""
    assert v.citations == [] and v.ranking == [] and v.metrics is None
    assert v.steps == [TraceStep(kind="step", label="legacy step")]
    assert v.memories == [] and v.agent_mode is None and v.created_at is None


def test_chat_message_and_request_version_contract_fields() -> None:
    now = datetime.now(UTC)
    snap = ChatAnswerVersion(
        content="first answer",
        citations=[Citation(index=1, document_id="d1", chunk_id="c1", snippet="s")],
        agent_mode="auto",
        created_at=now,
    )
    msg = ChatMessage(
        id="m1",
        role="assistant",
        content="current answer",
        created_at=now,
        agent_mode="agentic",
        previous_answers=[snap],
    )
    assert msg.previous_answers[0].content == "first answer"
    assert msg.agent_mode == "agentic"
    legacy = ChatMessage.model_validate(msg.model_dump() | {"previous_answers": None})
    assert legacy.previous_answers == []

    req = ChatRequest(question="find passport")
    assert req.force_agentic is False and req.target_user_message_id is None
    ev = ChatEvent(type="done", agent_mode="agentic")
    assert ev.agent_mode == "agentic"
