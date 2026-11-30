"""Fixtures for the on-demand live test against the Procore Developer Sandbox.

Run by a person with a local `.env`; CI and plain `uv run pytest` never reach this.
"""

import os
import uuid
from collections.abc import Iterator

import httpx
import pytest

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


@pytest.fixture
def live_tasks(live_settings: Settings, run_id: str) -> Iterator[TaskItems]:
    """A real adapter. Anything the test opened and left open is closed at teardown."""
    with httpx.Client(timeout=30.0) as http:
        tokens = TokenProvider(live_settings, http)
        client = ProcoreClient(live_settings, http, tokens)
        tasks = TaskItems(client, live_settings.project_id)
        try:
            yield tasks
        finally:
            leftovers = tasks.find(query=f"[procore-harness live {run_id}]")
            for task in leftovers:
                if task.status != "closed":
                    tasks.close(task.id)
