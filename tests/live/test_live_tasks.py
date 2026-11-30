import pytest

from procore_harness.procore import ProcoreAPIError, TaskItems

pytestmark = pytest.mark.live


def test_open_find_and_close_a_marked_task(
    live_tasks: TaskItems, run_id: str, capsys: pytest.CaptureFixture[str]
) -> None:
    marker = f"[procore-harness live {run_id}]"
    opened = live_tasks.open(f"{marker} open, find, close")
    with capsys.disabled():
        print(f"\nlive test created Task Item id={opened.id} marker={marker}")
    assert opened.status != "closed"

    found = live_tasks.find(query=marker)
    assert opened.id in [task.id for task in found]

    try:
        live_tasks.close(opened.id)
    except ProcoreAPIError as exc:
        pytest.fail(
            f"Close of Task Item {opened.id} failed with HTTP {exc.status_code}; "
            f"the multipart encoding in close_form_files may need correcting. Response: {exc}"
        )
    assert live_tasks.show(opened.id).status == "closed"
