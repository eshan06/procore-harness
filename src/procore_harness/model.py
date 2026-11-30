"""The model side of the agent loop: a small provider-neutral Protocol and the OpenAI adapter.

The loop in `agent.py` only talks to the `Model` Protocol, so tests drive it with a scripted fake
and CI never calls OpenAI.

The adapter uses OpenAI's Responses API through the official `openai` SDK, with strict function
tools. Pages read (platform.openai.com/docs links redirect to developers.openai.com):

- Function calling (strict tools, `function_call` output items, `function_call_output` results,
  `tool_choice`, `parallel_tool_calls`):
  https://platform.openai.com/docs/guides/function-calling
  = https://developers.openai.com/api/docs/guides/function-calling
- Why the Responses API ("Responses is recommended for all new projects"):
  https://platform.openai.com/docs/guides/migrate-to-responses
  = https://developers.openai.com/api/docs/guides/migrate-to-responses
- Default model ("For most API workflows, start with GPT-6.2 Sol at medium reasoning effort"):
  https://developers.openai.com/api/docs/guides/model-selection and
  https://platform.openai.com/docs/models (= https://developers.openai.com/api/docs/models)

Choices that follow from those pages: every tool has `strict: true` with `additionalProperties:
false` and every property required; `tool_choice` is "auto"; `parallel_tool_calls` is off so the
person sees and approves one write at a time; and `previous_response_id` carries the conversation,
so reasoning items never have to be replayed by hand.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from openai import OpenAI


@dataclass(frozen=True)
class ToolSpec:
    """One function tool: a name, a description, and a strict JSON schema for its arguments."""

    name: str
    description: str
    parameters: dict[str, Any]


@dataclass(frozen=True)
class ToolCall:
    """A tool call the model asked for. `arguments` is the raw JSON string, never trusted."""

    call_id: str
    name: str
    arguments: str


@dataclass(frozen=True)
class ToolResult:
    """What the harness answers to one ToolCall."""

    call_id: str
    output: str


@dataclass(frozen=True)
class ModelTurn:
    """One model response: some text for the person and any tool calls it wants run."""

    text: str
    tool_calls: tuple[ToolCall, ...] = ()


class Model(Protocol):
    """A tool-calling model session. One instance serves one run."""

    def start(self, request: str, *, instructions: str, tools: Sequence[ToolSpec]) -> ModelTurn:
        """Begin the conversation with the person's request and the tools on offer."""
        ...

    def send_results(self, results: Sequence[ToolResult]) -> ModelTurn:
        """Answer the previous turn's tool calls and get the next turn."""
        ...

    def send_message(self, text: str, *, tools: Sequence[ToolSpec]) -> ModelTurn:
        """Send the person's reply as a new user message in the same conversation.

        `tools` is the tool list to offer from now on; a blocked action's tool is not in it.
        """
        ...


class OpenAIResponsesModel:
    """`Model` backed by the OpenAI Responses API."""

    def __init__(self, client: OpenAI, model: str) -> None:
        self._client = client
        self._model = model
        self._instructions = ""
        self._tools: list[dict[str, Any]] = []
        self._previous_id: str | None = None

    def __repr__(self) -> str:
        return f"{type(self).__name__}(model={self._model!r})"

    def start(self, request: str, *, instructions: str, tools: Sequence[ToolSpec]) -> ModelTurn:
        self._instructions = instructions
        self._tools = [_tool_json(tool) for tool in tools]
        self._previous_id = None
        return self._create([{"role": "user", "content": request}])

    def send_results(self, results: Sequence[ToolResult]) -> ModelTurn:
        return self._create(
            [
                {"type": "function_call_output", "call_id": r.call_id, "output": r.output}
                for r in results
            ]
        )

    def send_message(self, text: str, *, tools: Sequence[ToolSpec]) -> ModelTurn:
        self._tools = [_tool_json(tool) for tool in tools]
        return self._create([{"role": "user", "content": text}])

    def _create(self, items: list[dict[str, Any]]) -> ModelTurn:
        # Optional parameters are left out, not sent as null; the API rejects an empty tools list.
        extra: dict[str, Any] = {}
        if self._tools:
            extra.update(tools=self._tools, tool_choice="auto", parallel_tool_calls=False)
        if self._previous_id is not None:
            extra["previous_response_id"] = self._previous_id
        response = self._client.responses.create(
            model=self._model,
            instructions=self._instructions,
            input=items,  # type: ignore[arg-type]
            **extra,
        )
        self._previous_id = response.id
        calls = tuple(
            ToolCall(call_id=item.call_id, name=item.name, arguments=item.arguments)
            for item in response.output
            if item.type == "function_call"
        )
        return ModelTurn(text=response.output_text, tool_calls=calls)


def _tool_json(tool: ToolSpec) -> dict[str, Any]:
    return {
        "type": "function",
        "name": tool.name,
        "description": tool.description,
        "parameters": tool.parameters,
        "strict": True,
    }
