from __future__ import annotations

import json
from typing import Any

import httpx2
from doktok_contracts.schemas import Citation
from doktok_core.chat.agentic_pai import run_agentic_pai_stream
from doktok_core.tools.base import ToolGateway, ToolRegistry, ToolResult
from doktok_core.tools.library import RetrieveArgs
from openai import AsyncOpenAI
from pydantic import BaseModel
from pydantic_ai.models.openai import OpenAIResponsesModel
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.settings import ModelSettings


class _Judge:
    def complete(self, prompt: str) -> str:
        return '{"verdict":"pass","grounded":true,"evidence_quote":"751,68 Euro"}'


class _RetrieveTool:
    name = "retrieve_passages"
    description = "search documents"
    args_model: type[BaseModel] = RetrieveArgs

    def run(self, tenant_id: str, args: RetrieveArgs) -> ToolResult:
        return ToolResult(
            tool=self.name,
            summary="[1] Krankenversicherung 2022: 751,68 Euro",
            citations=[
                Citation(
                    index=1,
                    document_id="dHex",
                    chunk_id="cHex",
                    original_filename="0000367.pdf",
                    page_start=1,
                    snippet="751,68 Euro",
                )
            ],
        )


def _sse(pairs: list[tuple[str, dict[str, Any]]]) -> bytes:
    chunks = [f"event: {name}\ndata: {json.dumps(payload)}\n\n" for name, payload in pairs]
    return "".join(chunks).encode()


def _base_response(status: str) -> dict[str, Any]:
    return {
        "id": "r1",
        "object": "response",
        "created_at": 1,
        "model": "gpt-6-luna",
        "status": status,
        "output": [],
    }


def _client(handler: Any) -> OpenAIResponsesModel:
    async_client = AsyncOpenAI(
        api_key="fake",
        base_url="https://api.openai.com/v1",
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)),
    )
    return OpenAIResponsesModel("gpt-6-luna", provider=OpenAIProvider(openai_client=async_client))


def test_openai_responses_sse_streams_through_bridge_with_reasoning_effort() -> None:
    msg_item = {
        "id": "m1",
        "type": "message",
        "status": "completed",
        "role": "assistant",
        "content": [{"type": "output_text", "text": "Hello world.", "annotations": []}],
    }
    completed = _base_response("completed")
    completed["output"] = [msg_item]
    completed["usage"] = {"input_tokens": 5, "output_tokens": 3, "total_tokens": 8}
    sse = _sse(
        [
            (
                "response.created",
                {"type": "response.created", "response": _base_response("in_progress")},
            ),
            (
                "response.output_item.added",
                {
                    "type": "response.output_item.added",
                    "output_index": 0,
                    "item": {**msg_item, "status": "in_progress", "content": []},
                },
            ),
            (
                "response.content_part.added",
                {
                    "type": "response.content_part.added",
                    "item_id": "m1",
                    "output_index": 0,
                    "content_index": 0,
                    "part": {"type": "output_text", "text": "", "annotations": []},
                },
            ),
            (
                "response.output_text.delta",
                {
                    "type": "response.output_text.delta",
                    "item_id": "m1",
                    "output_index": 0,
                    "content_index": 0,
                    "delta": "Hello ",
                    "logprobs": [],
                },
            ),
            (
                "response.output_text.delta",
                {
                    "type": "response.output_text.delta",
                    "item_id": "m1",
                    "output_index": 0,
                    "content_index": 0,
                    "delta": "world.",
                    "logprobs": [],
                },
            ),
            (
                "response.output_item.done",
                {"type": "response.output_item.done", "output_index": 0, "item": msg_item},
            ),
            ("response.completed", {"type": "response.completed", "response": completed}),
        ]
    )
    seen: list[dict[str, Any]] = []

    def handler(req: httpx2.Request) -> httpx2.Response:
        seen.append(json.loads(req.content))
        return httpx2.Response(200, content=sse, headers={"content-type": "text/event-stream"})

    reg = ToolRegistry()
    events = list(
        run_agentic_pai_stream(
            "t1",
            "say hello",
            model=_client(handler),
            model_settings=ModelSettings(thinking="medium"),
            judge_model=_Judge(),
            tools=[],
            tool_gateway=ToolGateway(reg),
        )
    )
    assert seen[0].get("reasoning", {}).get("effort") == "medium"
    assert seen[0].get("stream") is True
    assert "".join(e.delta for e in events if e.type == "token") == "Hello world."
    done = [e for e in events if e.type == "done"][-1]
    # Uncited general greeting without retrieved tool facts is not corpus-grounded.
    assert done.grounded is False


def test_openai_responses_tool_call_and_cited_answer_grounded() -> None:
    args_json = json.dumps({"query": "751,68"})
    fc_item = {
        "id": "fc1",
        "type": "function_call",
        "call_id": "call_1",
        "name": "retrieve_passages",
        "arguments": args_json,
        "status": "completed",
    }
    completed_fc = _base_response("completed")
    completed_fc["output"] = [fc_item]
    msg_item = {
        "id": "m1",
        "type": "message",
        "status": "completed",
        "role": "assistant",
        "content": [{"type": "output_text", "text": "Paid 751,68 [1].", "annotations": []}],
    }
    completed_txt = _base_response("completed")
    completed_txt["output"] = [msg_item]
    turn1 = _sse(
        [
            (
                "response.created",
                {"type": "response.created", "response": _base_response("in_progress")},
            ),
            (
                "response.output_item.added",
                {
                    "type": "response.output_item.added",
                    "output_index": 0,
                    "item": {**fc_item, "arguments": "", "status": "in_progress"},
                },
            ),
            (
                "response.function_call_arguments.delta",
                {
                    "type": "response.function_call_arguments.delta",
                    "item_id": "fc1",
                    "output_index": 0,
                    "delta": args_json,
                },
            ),
            (
                "response.function_call_arguments.done",
                {
                    "type": "response.function_call_arguments.done",
                    "item_id": "fc1",
                    "output_index": 0,
                    "arguments": args_json,
                },
            ),
            (
                "response.output_item.done",
                {"type": "response.output_item.done", "output_index": 0, "item": fc_item},
            ),
            ("response.completed", {"type": "response.completed", "response": completed_fc}),
        ]
    )
    turn2 = _sse(
        [
            (
                "response.created",
                {"type": "response.created", "response": _base_response("in_progress")},
            ),
            (
                "response.output_item.added",
                {
                    "type": "response.output_item.added",
                    "output_index": 0,
                    "item": {**msg_item, "status": "in_progress", "content": []},
                },
            ),
            (
                "response.output_text.delta",
                {
                    "type": "response.output_text.delta",
                    "item_id": "m1",
                    "output_index": 0,
                    "content_index": 0,
                    "delta": "Paid 751,68 [1].",
                    "logprobs": [],
                },
            ),
            (
                "response.output_item.done",
                {"type": "response.output_item.done", "output_index": 0, "item": msg_item},
            ),
            ("response.completed", {"type": "response.completed", "response": completed_txt}),
        ]
    )
    bodies = [turn1, turn2]
    seen: list[dict[str, Any]] = []

    def handler(req: httpx2.Request) -> httpx2.Response:
        seen.append(json.loads(req.content))
        return httpx2.Response(
            200, content=bodies.pop(0), headers={"content-type": "text/event-stream"}
        )

    reg = ToolRegistry()
    reg.register(_RetrieveTool())
    events = list(
        run_agentic_pai_stream(
            "t1",
            "how much was paid?",
            model=_client(handler),
            model_settings=ModelSettings(thinking="medium"),
            judge_model=_Judge(),
            tools=[_RetrieveTool()],
            tool_gateway=ToolGateway(reg),
        )
    )
    assert len(seen) == 2
    assert "".join(e.delta for e in events if e.type == "token") == "Paid 751,68 [1]."
    sources = [e for e in events if e.type == "sources"][-1].citations
    assert [s.document_id for s in sources] == ["dHex"]
    assert any(e.type == "ranking" for e in events)
    assert [e for e in events if e.type == "done"][-1].grounded is True
