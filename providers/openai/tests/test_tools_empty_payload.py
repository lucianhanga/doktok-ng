from __future__ import annotations

from unittest.mock import patch

from doktok_contracts.media import AgentMessage
from doktok_provider_openai import OpenAiChatModelProvider


def test_chat_with_tools_empty_tools_omits_tools_field() -> None:
    resp = type(
        "R",
        (),
        {
            "status_code": 200,
            "raise_for_status": lambda self: None,
            "json": lambda self: {
                "choices": [{"message": {"content": "ok"}}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 1},
            },
        },
    )()
    with patch("doktok_provider_openai.client.httpx.post", return_value=resp) as post:
        turn = OpenAiChatModelProvider("test-openai-model", "k").chat_with_tools(
            [AgentMessage(role="user", content="hi")], []
        )
    assert turn.text == "ok"
    assert "tools" not in post.call_args.kwargs["json"]
