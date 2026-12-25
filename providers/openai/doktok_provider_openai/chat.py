"""Chat/completion via OpenAI (used for RAG answering + reranking when selected in Settings)."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Iterator
from typing import Any

from doktok_contracts.media import AgentMessage, ChatChunk, LlmToolCall, LlmUsage, ToolCallTurn

from doktok_provider_openai.client import (
    openai_chat_with_tools,
    openai_chat_with_usage,
    openai_stream_responses,
    openai_stream_responses_messages,
)

logger = logging.getLogger("doktok.provider.openai")


def _to_openai_message(msg: AgentMessage) -> dict[str, Any]:
    """Map a contract AgentMessage to an OpenAI chat message."""
    if msg.role == "tool":
        return {"role": "tool", "tool_call_id": msg.tool_call_id or "", "content": msg.content}
    out: dict[str, Any] = {"role": msg.role, "content": msg.content}
    if msg.tool_calls:
        out["tool_calls"] = [
            {
                "id": tc.id,
                "type": "function",
                "function": {"name": tc.name, "arguments": json.dumps(tc.arguments)},
            }
            for tc in msg.tool_calls
        ]
    return out


_REASONING_PREFIXES = ("gpt-5", "gpt-6", "o1", "o3", "o4")


class OpenAiChatModelProvider:
    """``ChatModelProvider`` backed by OpenAI's chat completions endpoint."""

    def __init__(
        self,
        model: str,
        api_key: str,
        *,
        base_url: str = "https://api.openai.com/v1",
        timeout: float = 120.0,
        reasoning_effort: str | None = None,
    ) -> None:
        self._model = model
        self._api_key = api_key
        self._base_url = base_url
        self._timeout = timeout
        self._reasoning_effort = reasoning_effort
        self._last_usage: LlmUsage | None = None

    def _effective_effort(self, think: bool | None) -> str | None:
        """Per-call reasoning effort override: None uses configured default; False disables;
        True enables (configured effort when set, else 'medium'). Non-reasoning models -> None."""
        if not self._model.startswith(_REASONING_PREFIXES):
            return None
        off_effort = "none" if self._model.startswith("gpt-6") else "minimal"
        if think is None:
            return self._reasoning_effort
        if think is False:
            return off_effort
        if self._reasoning_effort and self._reasoning_effort not in ("none", "minimal"):
            return self._reasoning_effort
        return "medium"

    def get_last_usage(self) -> LlmUsage | None:
        return self._last_usage

    def complete(self, prompt: str) -> str:
        content, usage = openai_chat_with_usage(
            api_key=self._api_key,
            base_url=self._base_url,
            model=self._model,
            system="You are a careful assistant. Follow the user's instructions exactly.",
            user=prompt,
            timeout=self._timeout,
            reasoning_effort=self._reasoning_effort,
        )
        self._last_usage = usage
        return content.strip()

    def stream_complete(self, prompt: str, *, think: bool | None = None) -> Iterator[ChatChunk]:
        """Stream answer and reasoning-summary chunks via the OpenAI Responses API.

        Reasoning summary deltas (``kind="reasoning"``) are emitted when ``reasoning_effort`` is
        set and the model supports it; otherwise only ``kind="answer"`` chunks arrive.  ``think``
        overrides the configured ``reasoning_effort`` per call (None = configured default).

        Falls back to a single non-streaming answer chunk if the Responses API is unavailable or
        returns an error so the chat path never breaks.
        """
        effort = self._effective_effort(think)
        usage_out: list[dict[str, Any]] = []
        t0 = time.monotonic()
        try:
            for kind, text in openai_stream_responses(
                api_key=self._api_key,
                base_url=self._base_url,
                model=self._model,
                system="You are a careful assistant. Follow the user's instructions exactly.",
                user=prompt,
                timeout=self._timeout,
                reasoning_effort=effort,
                _usage_out=usage_out,
            ):
                yield ChatChunk(kind=kind, text=text)
        except Exception:
            logger.warning(
                "OpenAI Responses API stream failed; falling back to non-streaming complete()",
                exc_info=True,
            )
            yield ChatChunk(kind="answer", text=self.complete(prompt))
            return
        if usage_out:
            wall_ms = round((time.monotonic() - t0) * 1000)
            u = usage_out[0]
            details: dict[str, Any] = u.get("output_tokens_details") or {}
            reasoning_tokens = int(details.get("reasoning_tokens") or 0)
            output_tokens = int(u.get("output_tokens") or 0)
            self._last_usage = LlmUsage(
                prompt_tokens=int(u.get("input_tokens") or 0),
                answer_tokens=max(0, output_tokens - reasoning_tokens),
                reasoning_tokens=reasoning_tokens,
                wall_ms=wall_ms,
                estimated=not u,
            )

    def stream_reply(
        self, messages: list[AgentMessage], *, think: bool | None = None
    ) -> Iterator[ChatChunk]:
        """Stream the final answer from a full message list via the OpenAI Responses API.

        Maps the accumulated conversation (system + history + tool results) to Responses API input
        items so the model has full context.  Yields reasoning-summary and answer chunks identically
        to ``stream_complete``.  ``think`` overrides the configured ``reasoning_effort`` per call.

        Falls back to a single non-streaming answer chunk via the blocking ``complete()`` path if
        the Responses API is unavailable or returns an error, so agent mode never breaks.
        """
        effort = self._effective_effort(think)
        usage_out: list[dict[str, Any]] = []
        t0 = time.monotonic()
        try:
            for kind, text in openai_stream_responses_messages(
                api_key=self._api_key,
                base_url=self._base_url,
                model=self._model,
                messages=messages,
                timeout=self._timeout,
                reasoning_effort=effort,
                _usage_out=usage_out,
            ):
                yield ChatChunk(kind=kind, text=text)
        except Exception:
            logger.warning(
                "OpenAI Responses API stream_reply failed; falling back to complete()",
                exc_info=True,
            )
            # Build a single user prompt as a best-effort fallback from the last user message.
            last_user = next((m.content for m in reversed(messages) if m.role == "user"), "")
            yield ChatChunk(kind="answer", text=self.complete(last_user))
            return
        if usage_out:
            wall_ms = round((time.monotonic() - t0) * 1000)
            u = usage_out[0]
            details: dict[str, Any] = u.get("output_tokens_details") or {}
            reasoning_tokens = int(details.get("reasoning_tokens") or 0)
            output_tokens = int(u.get("output_tokens") or 0)
            self._last_usage = LlmUsage(
                prompt_tokens=int(u.get("input_tokens") or 0),
                answer_tokens=max(0, output_tokens - reasoning_tokens),
                reasoning_tokens=reasoning_tokens,
                wall_ms=wall_ms,
                estimated=not u,
            )

    def chat_with_tools(
        self,
        messages: list[AgentMessage],
        tools: list[dict[str, Any]],
        *,
        think: bool | None = None,
    ) -> ToolCallTurn:
        message, usage = openai_chat_with_tools(
            api_key=self._api_key,
            base_url=self._base_url,
            model=self._model,
            messages=[_to_openai_message(m) for m in messages],
            tools=tools,
            timeout=self._timeout,
            reasoning_effort=self._effective_effort(think),
        )
        self._last_usage = usage
        text = str(message.get("content") or "")
        calls: list[LlmToolCall] = []
        for raw in message.get("tool_calls") or []:
            fn = raw.get("function", {})
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {}
            calls.append(
                LlmToolCall(
                    id=str(raw.get("id") or fn.get("name", "")),
                    name=fn.get("name", ""),
                    arguments=args if isinstance(args, dict) else {},
                )
            )
        return ToolCallTurn(text=text, tool_calls=calls, usage=usage)
