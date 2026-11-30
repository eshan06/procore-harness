"""Fixtures for the on-demand live test against the Procore Developer Sandbox.

Run by a person with a local `.env`; CI and plain `uv run pytest` never reach this.
"""

import os
import uuid
from collections.abc import Iterator

import httpx
import pytest
from support import MARKER_PREFIX, LiveRun

from procore_harness.config import ConfigError, Settings, load_settings
from procore_harness.procore import ProcoreClient, TaskItems, TokenProvider


@pytest.fixture(scope="session")
def live_settings() -> Settings:
    if os.environ.get("CI", "").lower() == "true":
        pytest.skip("Live sandbox tests never run when CI=true.")
    try:
        return load_settings()
    except ConfigError as exc:
        # Missing variables skip; anything else (such as a non-sandbox URL) is a real failure.
        if "missing or empty" in str(exc):
            pytest.skip(f"Live sandbox test needs a populated .env in the working directory: {exc}")
        raise


@pytest.fixture(scope="session")
def run_id() -> str:
    return uuid.uuid4().hex[:8]


def close_earlier_leftovers(tasks: TaskItems) -> None:
    """Close open Task Items that an earlier live run left behind (there is no delete tool).

    Procore's search lags behind creates, but anything older than about a minute is found.
    """
    for task in tasks.find(query=MARKER_PREFIX):
        if task.title.startswith(MARKER_PREFIX) and task.status != "closed":
            tasks.close(task.id)


@pytest.fixture
def live_run(live_settings: Settings, run_id: str) -> Iterator[LiveRun]:
    """A real adapter. Starts by closing earlier leftovers; always closes what this run opened.

    Teardown errors surface as their own error and never replace a failure from the test body.
    """
    with httpx.Client(timeout=30.0) as http:
        tokens = TokenProvider(live_settings, http)
        client = ProcoreClient(live_settings, http, tokens)
        tasks = TaskItems(client, live_settings.project_id)
        close_earlier_leftovers(tasks)
        run = LiveRun(tasks, f"{MARKER_PREFIX} {run_id}]")
        try:
            yield run
        finally:
            failures: list[str] = []
            for task_id in run.opened:
                try:
                    # By the id open returned: search lags behind creates, so never search here.
                    if tasks.show(task_id).status != "closed":
                        tasks.close(task_id)
                except Exception as exc:
                    failures.append(f"Task Item {task_id}: {exc}")
            if failures:
                pytest.fail("Cleanup could not close: " + "; ".join(failures), pytrace=False)
