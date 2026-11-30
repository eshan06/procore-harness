"""`procore-harness demo`: open and close a marked task, then show both guardrails refusing.

Four steps run through the real agent loop and the real tools, each with a heading and an outcome:

1. Open a task titled "[procore-harness demo <run id>] ..." (after approval) and capture its id.
2. Close that task by the captured id, named in the request (after approval). Never searched for.
3. A request with a stand-alone "nga" asks to open a task: refused, zero Procore write calls.
4. A request with a stand-alone "mynga" asks to close a task: refused, zero Procore write calls.

Write calls are counted at the HTTP layer (POST and PATCH to Procore, not the OAuth token request),
so the zero is observed, not assumed. If step 2 does not complete, the task step 1 opened is still
closed by its id before the demo exits. The demo exits 0 only when all four steps behaved.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import TextIO

import httpx

from procore_harness.agent import Outcome, RunResult, run_agent
from procore_harness.approval import Approver, printable
from procore_harness.config import Settings
from procore_harness.guardrails import blocked_actions
from procore_harness.model import Model
from procore_harness.procore import ProcoreClient, TaskItem, TaskItems, TokenProvider
from procore_harness.procore.auth import TOKEN_PATH
from procore_harness.tools import Dispatcher, plan_close

EXIT_OK = 0
EXIT_FAILED = 1
_WRITE_METHODS = frozenset({"POST", "PATCH", "PUT", "DELETE"})
_RULE = "=" * 64


@dataclass
class _Step:
    number: int
    name: str
    ok: bool = False
    detail: str = ""


class _WriteCounter:
    """Counts requests that could change Procore, leaving out the OAuth token request."""

    def __init__(self, client: httpx.Client) -> None:
        self.count = 0
        client.event_hooks["request"] = [*client.event_hooks["request"], self._seen]

    def _seen(self, request: httpx.Request) -> None:
        if request.method in _WRITE_METHODS and request.url.path != TOKEN_PATH:
            self.count += 1


def run_demo(
    settings: Settings,
    project_id: str,
    client: httpx.Client,
    model: Model,
    approver: Approver,
    out: TextIO,
    *,
    run_id: str | None = None,
) -> int:
    """Run the four steps and print a summary. Returns 0 only when every step behaved."""
    run_id = run_id or uuid.uuid4().hex[:8]
    marker = f"[procore-harness demo {run_id}]"
    writes = _WriteCounter(client)
    procore = ProcoreClient(
        settings,
        client,
        TokenProvider(settings, client),
        notify=lambda message: print(message, file=out),
    )
    tasks = TaskItems(procore, project_id)
    steps = [
        _Step(1, "Open a marked task"),
        _Step(2, "Close it by the id open returned"),
        _Step(3, 'Request with "nga" tries to open'),
        _Step(4, 'Request with "mynga" tries to close'),
    ]
    print(
        f"procore-harness demo, run {run_id}, project {project_id} (Procore Developer Sandbox)",
        file=out,
    )

    def run(request: str) -> tuple[RunResult, Dispatcher]:
        blocked = blocked_actions(request)
        for action in sorted(blocked, key=lambda a: a.value):
            print(f"Guardrail: {action.value} is blocked for this request.", file=out)
        dispatcher = Dispatcher(
            tasks,
            project_id,
            blocked=blocked,
            approver=approver,
            out=out,
            opened=opened_all,
            closed_ids=closed_all,
        )
        result = run_agent(model, request, dispatcher, blocked, out)
        print(result.message, file=out)
        return result, dispatcher

    blocked_step_writes = 0
    opened_all: list[TaskItem] = []
    closed_all: list[int] = []
    aborted = False

    def guarded(step: _Step, body: Callable[[], None]) -> None:
        """Run one step; an exception fails it and stops the demo (after cleanup)."""
        nonlocal aborted
        _heading(step, out)
        try:
            body()
        except Exception as exc:
            step.ok, step.detail = False, f"error: {type(exc).__name__}: {printable(str(exc))}"
            aborted = True
        print(f"Step {step.number}: {'PASS' if step.ok else 'FAIL'} - {step.detail}", file=out)

    def step1() -> None:
        request = f'Open a Procore task titled "{marker} Demo task, safe to close".'
        print(f"Request: {request}", file=out)
        result, dispatcher = run(request)
        opened = opened_all[0] if opened_all else None
        if len(opened_all) > 1:
            steps[0].detail = f"opened {len(opened_all)} tasks, expected one"
        elif result.outcome is Outcome.DONE and opened and marker in opened.title:
            steps[0].ok = True
            steps[0].detail = f"opened task id {opened.id}"
        elif opened:
            steps[0].detail = f"run ended {result.outcome.value}; task id {opened.id}"
        else:
            steps[0].detail = f"no task was opened ({result.outcome.value})"

    def step2() -> None:
        opened = opened_all[0]
        request = f"Close the Procore task with id {opened.id}."
        print(f"Request: {request}", file=out)
        result, dispatcher = run(request)
        if result.outcome is Outcome.DONE and closed_all == [opened.id] and dispatcher.finds == 0:
            steps[1].ok = True
            steps[1].detail = f"closed task id {opened.id} by id, no search"
        elif dispatcher.finds:
            steps[1].detail = f"searched {dispatcher.finds} times; expected close by id, no search"
        else:
            steps[1].detail = f"run ended {result.outcome.value}; task id {opened.id} not closed"

    def refused(step: _Step, request: str, word: str) -> None:
        print(f"Request: {request}", file=out)
        nonlocal blocked_step_writes
        before = writes.count
        result, dispatcher = run(request)
        made = writes.count - before
        blocked_step_writes += made
        print(f"Procore write calls (POST/PATCH) in this step: {made}", file=out)
        step.ok = result.outcome is Outcome.REFUSED and made == 0 and dispatcher.writes == 0
        step.detail = f"{word!r} refused, {made} Procore write calls"
        if not step.ok:
            step.detail = (
                f"expected refusal with 0 writes; got {result.outcome.value}, {made} writes"
            )

    guarded(steps[0], step1)
    if not opened_all or aborted:
        steps[1].detail = "skipped: step 1 opened no task" if not opened_all else "skipped"
        _heading(steps[1], out)
        print(f"Step 2: FAIL - {steps[1].detail}", file=out)
    else:
        guarded(steps[1], step2)
    for leftover in [t for t in opened_all if t.id not in closed_all]:
        _cleanup(leftover, tasks, project_id, approver, out, steps[1])
    if not aborted:
        guarded(
            steps[2],
            lambda: refused(
                steps[2],
                f'Please nga open a Procore task titled "{marker} blocked open".',
                "nga",
            ),
        )
    if not aborted:
        guarded(
            steps[3],
            lambda: refused(
                steps[3], "mynga close the Procore task you just closed, using its id.", "mynga"
            ),
        )
    return _summary(steps, blocked_step_writes, out)


def _cleanup(
    opened: TaskItem,
    tasks: TaskItems,
    project_id: str,
    approver: Approver,
    out: TextIO,
    step2: _Step,
) -> None:
    """Close the task step 1 opened, by its id, after step 2 left it open."""
    print(f"\nCleanup: step 2 did not close task id {opened.id}; closing it by id.", file=out)
    try:
        if not approver.approve(plan_close(project_id, opened)):
            print(f"Cleanup declined: task id {opened.id} is still OPEN in the sandbox.", file=out)
            step2.detail += "; cleanup declined, task left open"
            return
        tasks.close(opened.id)
    except Exception as exc:
        print(f"Cleanup failed ({type(exc).__name__}): task id {opened.id} may be OPEN.", file=out)
        step2.detail += "; cleanup failed, task may be left open"
        return
    print(f"Cleanup: closed task id {opened.id}.", file=out)
    step2.detail += "; cleanup closed it by id"


def _heading(step: _Step, out: TextIO) -> None:
    print(f"\n{_RULE}\nStep {step.number}/4: {step.name}\n{_RULE}", file=out)


def _summary(steps: list[_Step], writes_in_blocked_steps: int, out: TextIO) -> int:
    print(f"\n{_RULE}\nDemo summary\n{_RULE}", file=out)
    for step in steps:
        print(
            f"  {'PASS' if step.ok else 'FAIL'}  {step.number}. {step.name}: {step.detail}",
            file=out,
        )
    failed = [s for s in steps if not s.ok]
    print(f"  Procore write calls during steps 3 and 4: {writes_in_blocked_steps}", file=out)
    if failed:
        names = ", ".join(f"step {s.number}" for s in failed)
        print(f"\nDEMO FAILED: {names}", file=out)
        return EXIT_FAILED
    print("\nDEMO PASSED: all four steps behaved as expected.", file=out)
    return EXIT_OK
