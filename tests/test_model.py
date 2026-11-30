"""The OpenAI adapter against a mocked HTTP transport: it sends strict tools and parses calls.

The openai SDK builds on `httpx2`, so its mock transport comes from there, not from `httpx`.
"""

import json
from typing import Any

import httpx2
from openai import OpenAI

from procore_harness.model import OpenAIResponsesModel, ToolCall, ToolResult
from procore_harness.tools import tool_specs


def response(output: list[dict[str, Any]], response_id: str) -> httpx2.Response:
    return httpx2.Response(
        200,
        json={
            "id": response_id,
            "object": "response",
            "created_at": 0,
            "model": "m",
            "status": "completed",
            "output": output,
            "parallel_tool_calls": False,
            "tool_choice": "auto",
            "tools": [],
        },
    )


def test_adapter_sends_strict_tools_and_chains_with_previous_response_id() -> None:
    sent: list[dict[str, Any]] = []
    replies = [
        response(
            [
                {
                    "type": "function_call",
                    "id": "fc_1",
                    "call_id": "call_9",
                    "name": "open_ticket",
                    "arguments": '{"title": "x"}',
                    "status": "completed",
                }
            ],
            "resp_1",
        ),
        response(
            [
                {
                    "type": "message",
                    "id": "msg_1",
                    "role": "assistant",
                    "status": "completed",
                    "content": [{"type": "output_text", "text": "all done", "annotations": []}],
                }
            ],
            "resp_2",
        ),
    ]

    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/v1/responses"
        sent.append(json.loads(request.content))
        return replies[len(sent) - 1]

    client = OpenAI(
        api_key="sk-test", http_client=httpx2.Client(transport=httpx2.MockTransport(handler))
    )
    model = OpenAIResponsesModel(client, "the-model")
    specs = list(tool_specs().values())

    first = model.start("open x", instructions="be careful", tools=specs)
    assert first.tool_calls == (ToolCall("call_9", "open_ticket", '{"title": "x"}'),)
    second = model.send_results([ToolResult("call_9", '{"ok": true}')])
    assert second.text == "all done" and second.tool_calls == ()

    one, two = sent
    assert one["model"] == "the-model" and one["instructions"] == "be careful"
    assert one["tool_choice"] == "auto" and one["parallel_tool_calls"] is False
    assert [t["name"] for t in one["tools"]] == ["find_tickets", "open_ticket", "close_ticket"]
    assert all(t["strict"] is True and t["type"] == "function" for t in one["tools"])
    assert "previous_response_id" not in one
    assert two["previous_response_id"] == "resp_1"
    assert two["input"] == [
        {"type": "function_call_output", "call_id": "call_9", "output": '{"ok": true}'}
    ]


def test_adapter_sends_a_reply_as_a_user_message_in_the_same_conversation() -> None:
    sent: list[dict[str, Any]] = []

    def answer(response_id: str, text: str) -> httpx2.Response:
        return response(
            [
                {
                    "type": "message",
                    "id": "msg",
                    "role": "assistant",
                    "status": "completed",
                    "content": [{"type": "output_text", "text": text, "annotations": []}],
                }
            ],
            response_id,
        )

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(json.loads(request.content))
        return answer(f"resp_{len(sent)}", "Close it?" if len(sent) == 1 else "ok")

    client = OpenAI(
        api_key="sk-test", http_client=httpx2.Client(transport=httpx2.MockTransport(handler))
    )
    model = OpenAIResponsesModel(client, "the-model")
    specs = list(tool_specs().values())
    model.start("I finished", instructions="be careful", tools=specs)
    model.send_message("yes", tools=specs[:2])

    one, two = sent
    assert two["previous_response_id"] == "resp_1"
    assert two["input"] == [{"role": "user", "content": "yes"}]
    assert two["instructions"] == "be careful"
    assert [t["name"] for t in two["tools"]] == ["find_tickets", "open_ticket"]
    assert len(one["tools"]) == 3
