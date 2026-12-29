from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import doktok_provider_openai.chat as chat_mod
import pytest
from doktok_contracts.media import AgentMessage, ChatChunk
from doktok_provider_openai.chat import OpenAiChatModelProvider


@pytest.fixture()
def capture(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    seen: dict[str, Any] = {}

    def fake_stream(**kwargs: Any) -> Iterator[tuple[str, str]]:
        seen["effort"] = kwargs.get("reasoning_effort")
        yield ("answer", "ok")

    def fake_stream_msgs(**kwargs: Any) -> Iterator[tuple[str, str]]:
        seen["effort"] = kwargs.get("reasoning_effort")
        yield ("answer", "ok")

    def fake_tools(**kwargs: Any) -> tuple[dict[str, Any], None]:
        seen["effort"] = kwargs.get("reasoning_effort")
        return {"content": "done"}, None

    monkeypatch.setattr(chat_mod, "openai_stream_responses", fake_stream)
    monkeypatch.setattr(chat_mod, "openai_stream_responses_messages", fake_stream_msgs)
    monkeypatch.setattr(chat_mod, "openai_chat_with_tools", fake_tools)
    return seen


def test_think_true_overrides_off_for_gpt6(capture: dict[str, Any]) -> None:
    p = OpenAiChatModelProvider("gpt-6-luna", "k", reasoning_effort="none")
    chunks = list(p.stream_complete("q", think=True))
    assert [c.text for c in chunks if isinstance(c, ChatChunk)] == ["ok"]
    assert capture["effort"] == "medium"

    list(p.stream_reply([AgentMessage(role="user", content="q")], think=True))
    assert capture["effort"] == "medium"

    turn = p.chat_with_tools([AgentMessage(role="user", content="q")], [], think=True)
    assert turn.text == "done" and capture["effort"] == "medium"

    list(p.stream_complete("q", think=False))
    assert capture["effort"] == "none"


def test_think_true_never_sends_effort_for_non_reasoning_model(capture: dict[str, Any]) -> None:
    p = OpenAiChatModelProvider("test-openai-model", "k", reasoning_effort=None)
    list(p.stream_complete("q", think=True))
    assert capture["effort"] is None
