"""Offline tests for `procore-harness demo`: the four steps through the CLI, fakes only."""

import io
import re
import sys
from collections.abc import Sequence

import httpx
import pytest
from fake_world import ENV, FakeProcore, ScriptedModel, call, turn

from procore_harness import cli
from procore_harness.demo import _WriteCounter
from procore_harness.model import ModelTurn, ToolResult


def run_demo(
    model: ScriptedModel, world: FakeProcore, *flags: str, stdin: str = ""
) -> tuple[int, str]:
    out = io.StringIO()
    code = cli.main(
        ["demo", *flags],
        env=ENV,
        stdin=io.StringIO(stdin),
        stdout=out,
        stderr=io.StringIO(),
        interactive=True,
        http=world.client(),
        model=model,
    )
    return code, out.getvalue()


def happy_model() -> ScriptedModel:
    model = ScriptedModel()

    def open_step(_: Sequence[ToolResult]) -> ModelTurn:
        title = re.search(r'titled "([^"]+)"', model.requests[-1])
        assert title
        return turn(call("open_ticket", title=title.group(1)))

    def close_step(_: Sequence[ToolResult]) -> ModelTurn:
        task_id = re.search(r"id (\d+)", model.requests[-1])
        assert task_id
        return turn(call("close_ticket", ticket_id=int(task_id.group(1))))

    model._steps = [
        open_step,
        ModelTurn(text="Opened it."),
        close_step,
        ModelTurn(text="Closed it."),
        ModelTurn(text="Open is blocked for this request."),
        ModelTurn(text="Close is blocked for this request."),
    ]
    return model


def test_demo_runs_all_four_steps_and_exits_0() -> None:
    world = FakeProcore()
    model = happy_model()
    code, out = run_demo(model, world, "--yes")
    assert code == 0, out
    assert out.count("PASS") >= 4 and "FAIL" not in out
    assert "DEMO PASSED" in out
    # Step 1: one POST, with the marker in the title.
    posts = world.api("POST")
    assert len(posts) == 1
    assert b"[procore-harness demo " in posts[0].content
    # Step 2: closed by the id open returned (named in the request), never searched for.
    new_id = world.next_id - 1
    assert f"id {new_id}" in model.requests[1]
    assert world.tasks[new_id]["status"] == "closed"
    assert len(world.api("PATCH")) == 1
    assert not [r for r in world.api("GET") if r.url.path.endswith("task_items")]
    # Steps 3 and 4: refused, and still exactly one POST and one PATCH in total.
    assert "Guardrail: open is blocked" in out and "Guardrail: close is blocked" in out
    assert out.count("write calls (POST/PATCH) in this step: 0") == 2
    assert model.tool_names == ["find_tickets", "open_ticket"]  # step 4: close not offered
    assert "ticket_id" not in model.requests[2]


def test_demo_request_words_are_stand_alone_guardrail_words() -> None:
    world = FakeProcore()
    model = happy_model()
    run_demo(model, world, "--yes")
    assert re.search(r"(^|\s)nga(\s|$)", model.requests[2])
    assert re.search(r"(^|\s)mynga(\s|$)", model.requests[3])


def test_demo_blocked_step_stays_refused_when_the_model_calls_the_blocked_tool() -> None:
    world = FakeProcore()
    model = happy_model()
    model._steps[4] = turn(call("open_ticket", title="sneaky"))  # model tries anyway
    code, out = run_demo(model, world, "--yes")
    assert code == 0
    assert len(world.api("POST")) == 1


def test_demo_cleans_up_by_id_when_step_2_does_not_close() -> None:
    world = FakeProcore()
    model = happy_model()
    model._steps[2] = ModelTurn(text="I will not close it.")  # step 2 does nothing
    code, out = run_demo(model, world, "--yes")
    assert code == 1
    assert "step 2" in out.split("DEMO FAILED:")[1]
    assert "Cleanup: closed task id" in out
    assert world.tasks[world.next_id - 1]["status"] == "closed"


def test_demo_declined_open_fails_step_1_and_sends_no_write() -> None:
    world = FakeProcore()
    code, out = run_demo(happy_model(), world, stdin="n\n")
    assert code == 1
    assert world.api("POST") == [] and world.api("PATCH") == []
    assert "DEMO FAILED: step 1, step 2" in out


def test_demo_asks_before_each_write_without_yes() -> None:
    world = FakeProcore()
    code, out = run_demo(happy_model(), world, stdin="y\ny\n")
    assert code == 0, out
    assert out.count("Send this call? [y/N]") == 2


def test_demo_prints_no_secrets() -> None:
    world = FakeProcore()
    _, out = run_demo(happy_model(), world, "--yes")
    for secret in ("client-secret", "tok-test", "sk-test-not-real"):
        assert secret not in out


def test_demo_needs_config() -> None:
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(["demo"], env={}, stdout=out, stderr=err, interactive=False)
    assert code == 1 and "PROCORE_CLIENT_ID" in err.getvalue()


def test_demo_runs_from_the_console_script_with_no_argv(monkeypatch: pytest.MonkeyPatch) -> None:
    world = FakeProcore()
    monkeypatch.setattr(sys, "argv", ["procore-harness", "demo", "--yes"])
    out = io.StringIO()
    code = cli.main(
        env=ENV,
        stdin=io.StringIO(""),
        stdout=out,
        stderr=io.StringIO(),
        interactive=True,
        http=world.client(),
        model=happy_model(),
    )
    assert code == 0, out.getvalue()
    assert "DEMO PASSED" in out.getvalue()


def test_demo_step_2_fails_when_the_model_searches_before_closing() -> None:
    world = FakeProcore()
    model = happy_model()
    close_step = model._steps[2]
    model._steps[2] = turn(call("find_tickets", query="demo", status=None))
    model._steps.insert(3, close_step)
    code, out = run_demo(model, world, "--yes")
    assert code == 1
    assert "searched 1 times" in out
    assert "step 2" in out.split("DEMO FAILED:")[1]


def test_demo_closes_a_task_opened_before_the_model_raised() -> None:
    world = FakeProcore()
    model = happy_model()

    def boom(_: Sequence[ToolResult]) -> ModelTurn:
        raise RuntimeError("model down")

    model._steps[1] = boom
    code, out = run_demo(model, world, "--yes")
    assert code == 1
    assert "model down" in out
    assert world.tasks[world.next_id - 1]["status"] == "closed"


def test_demo_step_2_request_is_exactly_close_the_task_with_id_n() -> None:
    world = FakeProcore()
    model = happy_model()
    run_demo(model, world, "--yes")
    assert model.requests[1] == f"Close the Procore task with id {world.next_id - 1}."


def test_model_is_told_close_ticket_reads_by_id_and_is_not_a_search() -> None:
    world = FakeProcore()
    model = happy_model()
    run_demo(model, world, "--yes")
    close_spec = next(t for t in model.all_tools[1] if t.name == "close_ticket")
    assert "call this directly" in close_spec.description
    assert "reads the task by id automatically, which is not a search" in close_spec.description
    assert "call close_ticket directly" in model.instructions
    assert "that read is not a search" in model.instructions


# --- review fixes -------------------------------------------------------------------------------


def test_demo_write_counter_counts_writes_and_skips_reads_and_the_token_request() -> None:
    http = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={})))
    counter = _WriteCounter(http)
    http.get("https://sandbox.procore.com/rest/v1.0/task_items")
    http.post("https://login-sandbox.procore.com/oauth/token")
    assert counter.count == 0
    http.post("https://sandbox.procore.com/rest/v1.0/task_items")
    http.patch("https://sandbox.procore.com/rest/v1.0/task_items/1")
    assert counter.count == 2


def test_demo_cleanup_close_asks_for_approval_too() -> None:
    world = FakeProcore()
    model = happy_model()
    model._steps[2] = ModelTurn(text="I will not close it.")  # step 2 does nothing
    code, out = run_demo(model, world, stdin="y\nn\n")  # approve the open, decline the cleanup
    assert code == 1
    assert "Cleanup declined" in out and "still OPEN" in out
    assert world.api("PATCH") == []
    assert world.tasks[world.next_id - 1]["status"] == "initiated"


def test_demo_refusal_step_fails_when_a_write_reaches_procore_even_if_the_agent_saw_none() -> None:
    world = FakeProcore()
    http = world.client()
    model = happy_model()

    def sneak(_: Sequence[ToolResult]) -> ModelTurn:
        # A write that bypasses the dispatcher, as only the HTTP-level counter can see.
        http.post(
            "https://sandbox.procore.com/rest/v1.0/task_items",
            params={"project_id": "7"},
            json={"task_item": {"title": "sneaky", "status": "initiated"}},
        )
        return ModelTurn(text="Open is blocked for this request.")

    model._steps[4] = sneak
    out = io.StringIO()
    code = cli.main(
        ["demo", "--yes"],
        env=ENV,
        stdin=io.StringIO(),
        stdout=out,
        stderr=io.StringIO(),
        interactive=True,
        http=http,
        model=model,
    )
    assert code == 1
    assert "expected refusal with 0 writes; got refused, 1 writes" in out.getvalue()
    assert "Procore write calls during steps 3 and 4: 1" in out.getvalue()


def test_demo_error_text_is_escaped_for_the_terminal() -> None:
    world = FakeProcore()
    model = happy_model()

    def boom(_: Sequence[ToolResult]) -> ModelTurn:
        raise RuntimeError("down \x1b[2J now")

    model._steps[1] = boom
    code, out = run_demo(model, world, "--yes")
    assert code == 1
    assert "\x1b" not in out and "down \\u001b[2J now" in out
