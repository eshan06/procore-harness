"""Task Items adapter: find, show, open, and close tickets in the Procore Tasks tool.

The Tasks tool is the Task Items API (`/rest/v1.0/task_items`). `/rest/v1.0/tasks` is the legacy
Schedule tool and is never used here. Shapes were checked against the Procore reference:
https://developers.procore.com/reference/rest/task-items?version=latest

- Find: GET /rest/v1.0/task_items?project_id=...  with `filters[query]`, `filters[status]`,
  `filters[id]`, `page`, and `per_page`. The array filters are documented as `style: form`,
  `explode: false`, so several values are sent comma-joined in one parameter.
- Show: GET /rest/v1.0/task_items/{id}?project_id=...
- Open: POST /rest/v1.0/task_items?project_id=... with JSON
  `{"task_item": {"title": ..., "status": "initiated"}}` (201 Created). The reference lists
  `status` as optional, but the live sandbox rejects a create without it with HTTP 422, so it
  is always sent.
- Close: PATCH /rest/v1.0/task_items/{id}?project_id=... as multipart/form-data with only the
  bracketed form field `task_item[status]` set to `closed` (200 OK). The docs do not say how to
  encode the nested field in multipart. The reference's code sample sends `task_item` as one
  JSON-string form part, but the live sandbox rejects that with HTTP 400 "Task item must be an
  object"; the bracketed field is what works. `close_form_files` below is the one place that
  builds it.

There is deliberately no delete and no general edit: close sets only the status.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import httpx

from procore_harness.procore.client import ProcoreClient

TASK_ITEMS_PATH = "/rest/v1.0/task_items"
OPEN_STATUS = "initiated"
CLOSED_STATUS = "closed"
DEFAULT_PER_PAGE = 100


class TaskParseError(RuntimeError):
    """Procore answered 2xx but the body was not a Task Item as documented."""


@dataclass(frozen=True)
class TaskItem:
    """The compact view of a Task Item that the harness needs."""

    id: int
    title: str
    status: str
    number: str | None = None
    due_date: str | None = None
    assignee_name: str | None = None


@dataclass(frozen=True)
class TaskPage:
    """One page of Task Items, and whether Procore has more matches than this page holds."""

    tickets: list[TaskItem]
    has_more: bool
    total: int | None = None  # Procore's `Total` header, when it sends one


def close_form_files(status: str = CLOSED_STATUS) -> dict[str, tuple[None, str]]:
    """The multipart body that sets a Task Item's status.

    One plain form field named `task_item[status]`. The `None` filename keeps it a form field,
    not a file upload, and passing `files` makes httpx send multipart/form-data. Do not send
    `task_item` as a JSON string: Procore answers 400 "Task item must be an object".
    """
    return {"task_item[status]": (None, status)}


class TaskItems:
    """Find, show, open, and close Task Items in one project."""

    def __init__(self, client: ProcoreClient, project_id: str) -> None:
        self._client = client
        self._project_id = project_id

    def __repr__(self) -> str:
        return f"{type(self).__name__}(project_id={self._project_id!r})"

    def find(
        self,
        *,
        query: str | None = None,
        status: Sequence[str] | None = None,
        ids: Sequence[int] | None = None,
        page: int = 1,
        per_page: int = DEFAULT_PER_PAGE,
    ) -> list[TaskItem]:
        """Return one page of Task Items, filtered by text, status, or ID."""
        return self.find_page(
            query=query, status=status, ids=ids, page=page, per_page=per_page
        ).tickets

    def find_page(
        self,
        *,
        query: str | None = None,
        status: Sequence[str] | None = None,
        ids: Sequence[int] | None = None,
        page: int = 1,
        per_page: int = DEFAULT_PER_PAGE,
    ) -> TaskPage:
        """Like `find`, but also says whether more matches exist beyond this page.

        Procore documents `Total`, `Per-Page`, and `Link` headers on this endpoint. A `Link` with
        rel="next" or a `Total` larger than the items covered so far means more; with neither
        header, a full page is treated as possibly cut off.
        """
        params: dict[str, Any] = {
            "project_id": self._project_id,
            "page": page,
            "per_page": per_page,
        }
        if query:
            params["filters[query]"] = query
        if status:
            params["filters[status]"] = ",".join(status)
        if ids:
            params["filters[id]"] = ",".join(str(i) for i in ids)
        response = self._client.get(TASK_ITEMS_PATH, params=params)
        body = response.json()
        if not isinstance(body, list):
            raise TaskParseError("Expected a JSON list from the Task Items list endpoint.")
        tickets = [_parse_task(item) for item in body]
        total = _header_int(response, "Total")
        if "next" in response.links:
            has_more = True
        elif total is not None:
            has_more = total > (page - 1) * per_page + len(tickets)
        else:
            has_more = len(tickets) >= per_page
        return TaskPage(tickets, has_more, total)

    def show(self, task_id: int) -> TaskItem:
        """Return one Task Item."""
        response = self._client.get(
            f"{TASK_ITEMS_PATH}/{task_id}", params={"project_id": self._project_id}
        )
        return _parse_task(response.json())

    def open(self, title: str) -> TaskItem:
        """Create a Task Item with a title and the initial status; Procore fills in the rest."""
        if not title.strip():
            raise ValueError("A Task Item needs a non-empty title.")
        response = self._client.post(
            TASK_ITEMS_PATH,
            params={"project_id": self._project_id},
            json={"task_item": {"title": title, "status": OPEN_STATUS}},
        )
        return _parse_task(response.json())

    def close(self, task_id: int) -> TaskItem:
        """Close a Task Item by sending only its status, as multipart form data."""
        response = self._client.patch(
            f"{TASK_ITEMS_PATH}/{task_id}",
            params={"project_id": self._project_id},
            files=close_form_files(),
        )
        return _parse_task(response.json())


def _parse_task(raw: object) -> TaskItem:
    if not isinstance(raw, Mapping):
        raise TaskParseError("Expected a JSON object for a Task Item.")
    task_id = raw.get("id")
    title = raw.get("title")
    status = raw.get("status")
    if isinstance(task_id, bool) or not isinstance(task_id, int) or not isinstance(title, str):
        raise TaskParseError("Task Item is missing an integer id or a string title.")
    if not isinstance(status, str):
        raise TaskParseError("Task Item is missing a status; use the normal or extended view.")
    assignee = raw.get("assignee")
    assignee_name = assignee.get("name") if isinstance(assignee, Mapping) else None
    return TaskItem(
        id=task_id,
        title=title,
        status=status,
        number=_optional_str(raw.get("number")),
        due_date=_optional_str(raw.get("due_date")),
        assignee_name=_optional_str(assignee_name),
    )


def _header_int(response: httpx.Response, name: str) -> int | None:
    try:
        return int(response.headers[name])
    except (KeyError, ValueError):
        return None


def _optional_str(value: object) -> str | None:
    return value if isinstance(value, str) else None
