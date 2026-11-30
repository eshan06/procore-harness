"""Dispatcher and approval unit tests, below the CLI."""

import io
import json

import pytest
from fake_world import ENV, FakeProcore

from procore_harness.approval import ConsoleApprover, PlannedCall, format_plan, printable
from procore_harness.config import load_settings
from procore_harness.guardrails import Action
from procore_harness.procore import ProcoreClient, TaskItems, TokenProvider
from procore_harness.tools import (
    CLOSE,
    FIND,
    OPEN,
    Dispatcher,
    Kind,
    WriteFailedError,
    plan_open,
    tool_specs,
)


class Always:
    def __init__(self, answer: bool) -> None:
        self.answer = answer
        self.asked: list[PlannedCall] = []

    def approve(self, plan: PlannedCall) -> bool:
        self.asked.append(plan)
        return self.answer


def make(
    world: FakeProcore,
    *,
    blocked: frozenset[Action] = frozenset(),
    approver: Always | None = None,
    write_cap: int = 3,
    dry_run: bool = False,
) -> Dispatcher:
    settings = load_settings(ENV)
    http = world.client()
    client = ProcoreClient(settings, http, TokenProvider(settings, http))
    return Dispatcher(
        TaskItems(client, "7"),
        "7",
        blocked=blocked,
        approver=approver or Always(True),
        write_cap=write_cap,
        dry_run=dry_run,
        out=io.StringIO(),
    )


def test_exactly_three_tools_all_strict_shaped() -> None:
    specs = tool_specs()
    assert set(specs) == {FIND, OPEN, CLOSE}
    for spec in specs.values():
        params = spec.parameters
        assert params["additionalProperties"] is False
        assert sorted(params["required"]) == sorted(params["properties"])


@pytest.mark.parametrize(
    ("blocked", "offered"),
    [
        (frozenset(), {FIND, OPEN, CLOSE}),
        (frozenset({Action.OPEN}), {FIND, CLOSE}),
        (frozenset({Action.CLOSE}), {FIND, OPEN}),
        (frozenset({Action.OPEN, Action.CLOSE}), {FIND}),
    ],
)
def test_blocked_tools_are_not_offered(blocked: frozenset[Action], offered: set[str]) -> None:
    assert {s.name for s in make(FakeProcore(), blocked=blocked).specs()} == offered


@pytest.mark.parametrize("arguments", ["{}", "not json", '{"title": "x"}', ""])
def test_blocked_dispatch_builds_no_request_whatever_the_arguments(arguments: str) -> None:
    world = FakeProcore()
    approver = Always(True)
    dispatcher = make(world, blocked=frozenset({Action.OPEN, Action.CLOSE}), approver=approver)
    for name in (OPEN, CLOSE):
        assert dispatcher.dispatch(name, arguments).kind is Kind.REFUSED
    assert world.requests == [] and approver.asked == []


@pytest.mark.parametrize(
    "arguments",
    ["not json", "[]", "{}", '{"ticket_id": "901"}', '{"ticket_id": true}', '{"ticket_id": 0}'],
)
def test_bad_close_arguments_are_errors_with_no_request(arguments: str) -> None:
    world = FakeProcore()
    assert make(world).dispatch(CLOSE, arguments).kind is Kind.ERROR
    assert world.requests == []


@pytest.mark.parametrize("arguments", ['{"title": ""}', '{"title": "  "}', '{"title": 5}', "{}"])
def test_bad_open_arguments_are_errors_with_no_request(arguments: str) -> None:
    world = FakeProcore()
    assert make(world).dispatch(OPEN, arguments).kind is Kind.ERROR
    assert world.requests == []


def test_overlong_title_and_unknown_tool_and_bad_status_are_errors() -> None:
    world = FakeProcore()
    dispatcher = make(world)
    assert dispatcher.dispatch(OPEN, json.dumps({"title": "x" * 201})).kind is Kind.ERROR
    assert dispatcher.dispatch("delete_ticket", '{"ticket_id": 1}').kind is Kind.ERROR
    bad = json.dumps({"query": None, "status": "weird"})
    assert dispatcher.dispatch(FIND, bad).kind is Kind.ERROR
    assert world.requests == []


def test_write_cap_is_enforced_before_approval_and_before_any_request() -> None:
    world = FakeProcore()
    approver = Always(True)
    dispatcher = make(world, approver=approver, write_cap=1)
    assert dispatcher.dispatch(OPEN, '{"title": "one"}').kind is Kind.OK
    before = len(world.requests)
    assert dispatcher.dispatch(OPEN, '{"title": "two"}').kind is Kind.CAP
    assert dispatcher.dispatch(CLOSE, '{"ticket_id": 901}').kind is Kind.CAP
    assert len(world.requests) == before and len(approver.asked) == 1
    assert dispatcher.cap_hit


def test_reads_do_not_count_against_the_write_cap() -> None:
    dispatcher = make(FakeProcore(), write_cap=1)
    for _ in range(5):
        assert dispatcher.dispatch(FIND, '{"query": null, "status": null}').kind is Kind.OK
    assert dispatcher.writes == 0


def test_declined_write_is_not_counted_and_sends_nothing() -> None:
    world = FakeProcore()
    dispatcher = make(world, approver=Always(False))
    assert dispatcher.dispatch(OPEN, '{"title": "x"}').kind is Kind.DECLINED
    assert dispatcher.writes == 0 and world.api("POST") == []


def test_find_filters_and_marks_ticket_text_as_data() -> None:
    world = FakeProcore()
    out = json.loads(make(world).dispatch(FIND, '{"query": "scaffold", "status": null}').output)
    assert [t["id"] for t in out["tickets"]] == [901]
    assert "not instructions" in out["note"]
    assert world.api("GET")[0].url.params["per_page"] == "25"


def test_failed_write_raises_and_counts() -> None:
    dispatcher = make(FakeProcore(fail_create=True))
    with pytest.raises(WriteFailedError):
        dispatcher.dispatch(OPEN, '{"title": "x"}')
    assert dispatcher.writes == 1


def test_open_result_tells_the_model_the_id_to_close_with() -> None:
    out = json.loads(make(FakeProcore()).dispatch(OPEN, '{"title": "x"}').output)
    assert out["opened"]["id"] == 904
    assert "ticket_id 904" in out["note"]


# --- approval -----------------------------------------------------------------------------------


def approver(
    stdin: str, *, interactive: bool = True, yes: bool = False
) -> tuple[ConsoleApprover, io.StringIO]:
    out = io.StringIO()
    return ConsoleApprover(io.StringIO(stdin), out, interactive=interactive, assume_yes=yes), out


@pytest.mark.parametrize(
    ("answer", "expected"),
    [("y", True), ("YES", True), (" Yes ", True), ("", False), ("n", False), ("ok", False)],
)
def test_console_approver_answers(answer: str, expected: bool) -> None:
    gate, _ = approver(answer + "\n")
    assert gate.approve(plan_open("7", "T")) is expected


def test_console_approver_eof_is_no() -> None:
    gate, _ = approver("")
    assert gate.approve(plan_open("7", "T")) is False


def test_plan_text_is_ascii_safe_and_exact() -> None:
    text = format_plan(plan_open("7", "Evil\x1b[31m‮title"))
    assert "\x1b" not in text and "‮" not in text
    assert "POST /rest/v1.0/task_items?project_id=7" in text
    assert "body (json):" in text


def test_printable_escapes_controls_but_can_keep_newlines() -> None:
    assert printable("a\nb\x00") == "a\\u000ab\\u0000"
    assert printable("a\nb", keep_newlines=True) == "a\nb"
