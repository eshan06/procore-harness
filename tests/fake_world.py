"""Shared offline fakes: a stateful fake Procore sandbox and a scripted fake model.

The fake Procore sits behind `httpx.MockTransport`, so the real client, adapter, and dispatcher run
unchanged. It records every request, including OAuth token requests, so a test can prove a blocked
call reached zero HTTP requests.
"""

from __future__ import annotations

import io
import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx

from procore_harness import cli
from procore_harness.model import ModelTurn, ToolCall, ToolResult, ToolSpec

BASE_PATH = "/rest/v1.0/task_items"
VALID_STATUSES = {"initiated", "in_progress", "ready_for_review", "closed", "void"}
ENV = {
    "PROCORE_CLIENT_ID": "client-id",
    "PROCORE_CLIENT_SECRET": "client-secret",
    "PROCORE_COMPANY_ID": "42",
    "PROCORE_PROJECT_ID": "7",
    "PROCORE_API_BASE": "https://sandbox.procore.com",
    "PROCORE_AUTH_BASE": "https://login-sandbox.procore.com",
    "OPENAI_API_KEY": "sk-test-not-real",
}


def _task(task_id: int, title: str, status: str = "initiated") -> dict[str, Any]:
    return {"id": task_id, "number": f"T-{task_id}", "title": title, "status": status}


def multipart_fields(request: httpx.Request) -> dict[str, str]:
    match = re.fullmatch(r"multipart/form-data; boundary=(\S+)", request.headers["Content-Type"])
    assert match, request.headers["Content-Type"]
    delimiter = b"--" + match.group(1).encode()
    fields: dict[str, str] = {}
    for raw in request.content.split(delimiter)[1:-1]:
        head, _, value = raw.strip(b"\r\n").partition(b"\r\n\r\n")
        name = re.search(r'name="([^"]+)"', head.decode())
        assert name
        fields[name.group(1)] = value.decode()
    return fields


@dataclass
class FakeProcore:
    """A tiny Task Items backend. Search lags: tasks created in this run never show in a list."""

    tasks: dict[int, dict[str, Any]] = field(
        default_factory=lambda: {
            901: _task(901, "Check scaffold tags"),
            902: _task(902, "Review shop drawings", "in_progress"),
            903: _task(903, "Old task", "closed"),
        }
    )
    requests: list[httpx.Request] = field(default_factory=list)
    next_id: int = 904
    fail_create: bool = False
    listed: set[int] = field(default_factory=lambda: {901, 902, 903})
    paging_headers: bool = True  # send Total and Per-Page like Procore; off to test a bare list

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self._handle))

    def api(self, method: str) -> list[httpx.Request]:
        """Requests to the API host (not OAuth) with this method."""
        return [r for r in self.requests if r.method == method and r.url.path != "/oauth/token"]

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == "/oauth/token":
            return httpx.Response(200, json={"access_token": "tok-test", "expires_in": 5400})
        path = request.url.path
        task_id = int(path.rsplit("/", 1)[1]) if path != BASE_PATH else None
        if request.method == "GET" and task_id is None:
            query = request.url.params.get("filters[query]", "").casefold()
            found = [
                t
                for i, t in self.tasks.items()
                if i in self.listed and query in t["title"].casefold()
            ]
            total = len(found)
            per_page = int(request.url.params.get("per_page", total or 1))
            page = int(request.url.params.get("page", 1))
            headers = (
                {"Total": str(total), "Per-Page": str(per_page)} if self.paging_headers else {}
            )
            return httpx.Response(
                200, json=found[(page - 1) * per_page : page * per_page], headers=headers
            )
        if request.method == "GET":
            assert task_id is not None
            if task_id not in self.tasks:
                return httpx.Response(404, json={"errors": "not found"})
            return httpx.Response(200, json=self.tasks[task_id])
        if request.method == "POST" and task_id is None:
            if self.fail_create:
                return httpx.Response(500, json={"errors": "boom"})
            item = json.loads(request.content)["task_item"]
            if item.get("status") not in VALID_STATUSES:
                return httpx.Response(422, json={"errors": {"status": ["invalid"]}})
            self.tasks[self.next_id] = _task(self.next_id, item["title"], item["status"])
            self.next_id += 1
            return httpx.Response(201, json=self.tasks[self.next_id - 1])
        if request.method == "PATCH" and task_id in self.tasks:
            fields = multipart_fields(request)
            if "task_item[status]" not in fields:
                return httpx.Response(400, json={"errors": "Task item must be an object"})
            self.tasks[task_id]["status"] = fields["task_item[status]"]
            return httpx.Response(200, json=self.tasks[task_id])
        return httpx.Response(405, json={"message": "unexpected request"})


def call(name: str, call_id: str = "call_1", **arguments: Any) -> ToolCall:
    return ToolCall(call_id=call_id, name=name, arguments=json.dumps(arguments))


Step = ModelTurn | Callable[[Sequence[ToolResult]], ModelTurn]


class ScriptedModel:
    """Plays a fixed list of turns. A step may be a function of the previous tool results."""

    def __init__(self, *steps: Step, repeat_last: bool = False) -> None:
        self._steps = list(steps)
        self._repeat_last = repeat_last
        self.requests: list[str] = []
        self.tools: list[ToolSpec] = []
        self.all_tools: list[list[ToolSpec]] = []  # the tools offered at each start
        self.results: list[list[ToolResult]] = []
        self.messages: list[str] = []  # the person's follow-up replies
        self.message_tools: list[list[str]] = []  # tool names on offer with each reply
        self.turns = 0

    def start(self, request: str, *, instructions: str, tools: Sequence[ToolSpec]) -> ModelTurn:
        self.requests.append(request)
        self.tools = list(tools)
        self.all_tools.append(list(tools))
        self.instructions = instructions
        return self._next([])

    def send_results(self, results: Sequence[ToolResult]) -> ModelTurn:
        self.results.append(list(results))
        return self._next(results)

    def send_message(self, text: str, *, tools: Sequence[ToolSpec]) -> ModelTurn:
        self.messages.append(text)
        self.message_tools.append([t.name for t in tools])
        return self._next([])

    def _next(self, results: Sequence[ToolResult]) -> ModelTurn:
        self.turns += 1
        if not self._steps:
            return ModelTurn(text="(script ended)")
        step = self._steps[0] if self._repeat_last and len(self._steps) == 1 else self._steps.pop(0)
        return step(results) if callable(step) else step

    @property
    def tool_names(self) -> list[str]:
        return [t.name for t in self.tools]


def turn(*calls: ToolCall, text: str = "") -> ModelTurn:
    return ModelTurn(text=text, tool_calls=tuple(calls))


@dataclass
class Run:
    code: int
    out: str
    err: str


def run_cli(
    request: str,
    model: ScriptedModel,
    world: FakeProcore,
    *flags: str,
    stdin: str = "",
    interactive: bool = True,
) -> Run:
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(
        [request, *flags],
        env=ENV,
        stdin=io.StringIO(stdin),
        stdout=out,
        stderr=err,
        interactive=interactive,
        http=world.client(),
        model=model,
    )
    return Run(code, out.getvalue(), err.getvalue())
