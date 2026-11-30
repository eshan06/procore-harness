import time

import pytest
from support import LiveRun

from procore_harness.procore import ProcoreAPIError, TaskItem

pytestmark = pytest.mark.live

# Procore's Task search lags behind creates by up to about a minute.
FIND_TIMEOUT_SECONDS = 30.0
FIND_POLL_SECONDS = 3.0


def find_by_marker(live_run: LiveRun, task_id: int) -> list[TaskItem]:
    """Poll find until the new task shows up or the timeout passes; return the last result."""
    deadline = time.monotonic() + FIND_TIMEOUT_SECONDS
    while True:
        found = live_run.tasks.find(query=live_run.marker)
        if task_id in [task.id for task in found] or time.monotonic() >= deadline:
            return found
        time.sleep(FIND_POLL_SECONDS)


def test_open_find_and_close_a_marked_task(
    live_run: LiveRun, capsys: pytest.CaptureFixture[str]
) -> None:
    opened = live_run.open("open, find, close")
    with capsys.disabled():
        print(f"\nlive test created Task Item id={opened.id} marker={live_run.marker}")
    assert opened.status == "initiated"

    found = find_by_marker(live_run, opened.id)
    assert opened.id in [task.id for task in found], (
        f"find by marker did not return Task Item {opened.id} within {FIND_TIMEOUT_SECONDS:.0f}s"
    )

    try:
        live_run.tasks.close(opened.id)  # by the id open returned, never a search result
    except ProcoreAPIError as exc:
        pytest.fail(
            f"Close of Task Item {opened.id} failed with HTTP {exc.status_code}; "
            f"the multipart encoding in close_form_files may need correcting. Response: {exc}"
        )
    assert live_run.tasks.show(opened.id).status == "closed"
